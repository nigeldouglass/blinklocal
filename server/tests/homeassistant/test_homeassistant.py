"""Home Assistant, against a small server that behaves like its REST API."""

import asyncio
import json
import logging
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="ha-test-"))

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import homeassistant
from app.account import auth
from app.ai.store import SettingsError
from app.homeassistant import client, pictures, publisher, router, store

TOKEN = "secret-token-abc"


class FakeHomeAssistant(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.states, self.events, self.sent, self.calls = {}, [], [], []
        self.fail = None        # an HTTP status to answer everything with
        self.broken = set()     # notify services that fail
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body, **headers):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self):
        ha, path = self.server, self.path
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size)) if size else None
        ha.calls.append((self.command, path))
        if ha.fail:
            return self.reply(ha.fail, {}, Location="http://127.0.0.1:1/")
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            return self.reply(401, {"message": "Unauthorized"})
        if path == "/api/":
            return self.reply(200, {"message": "API running."})
        if path == "/api/config":
            return self.reply(200, {"version": "2026.12.1", "location_name": "Home"})
        if path == "/api/services":
            return self.reply(200, [{"domain": "light", "services": {"turn_on": {}}},
                                    {"domain": "notify", "services": {
                                        "notify": {}, "send_message": {}, "kitchen_speaker": {},
                                        "mobile_app_sams_iphone": {}}}])
        if path.startswith("/api/services/notify/"):
            service = path.rsplit("/", 1)[1]
            if service in ha.broken:
                return self.reply(500, {})
            ha.sent.append((service, body))
            return self.reply(200, [])
        if path.startswith("/api/events/"):
            ha.events.append((path.rsplit("/", 1)[1], body))
            return self.reply(200, {"message": "Event fired."})
        if path.startswith("/api/states/"):
            entity = path.rsplit("/", 1)[1]
            if self.command == "POST":
                new = entity not in ha.states
                ha.states[entity] = body
                return self.reply(201 if new else 200, body)
            if entity not in ha.states:
                return self.reply(404, {"message": "Entity not found."})
            if self.command == "DELETE":
                del ha.states[entity]
                return self.reply(200, {"message": "Entity removed."})
            return self.reply(200, ha.states[entity])
        self.reply(404, {})

    do_GET = do_POST = do_DELETE = handle_any


class Session:
    def __init__(self):
        self.cams = [
            {"name": "House", "camera_id": 11, "online": True, "battery": "low",
             "temperature_c": 6.04},
            {"name": "Pear Tree", "camera_id": 12, "online": False, "battery": 80,
             "temperature_c": None}]

    def camera_list(self):
        return self.cams


class Clips:
    clips = [{"id": "c2", "camera": "House", "timestamp": "2026-12-30T18:00:00+00:00"},
             {"id": "c1", "camera": "House", "timestamp": "2026-12-30T17:00:00+00:00"}]

    def all_clips(self):
        return self.clips


RECORDS = {"c1": {"tags": ["hedgehog"], "summary": "A hedgehog. " * 40}}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for patch in (mock.patch.dict(os.environ, DATA_DIR=self.dir.name),
                      mock.patch("app.ai.service.get_record", RECORDS.get)):
            patch.start()
            self.addCleanup(patch.stop)
        self.ha = FakeHomeAssistant()
        self.addCleanup(self.ha.server_close)
        self.addCleanup(self.ha.shutdown)

    def connect(self, **more):
        store.update({"url": self.ha.url, "token": TOKEN, **more})


class SettingsTests(Base):
    def test_off_until_address_and_token_are_saved(self):
        self.assertFalse(homeassistant.available())
        store.update({"url": self.ha.url})
        self.assertFalse(homeassistant.available())
        store.update({"token": TOKEN})
        self.assertTrue(homeassistant.available())

    def test_token_is_alone_in_a_private_file(self):
        self.connect()
        folder = os.path.join(self.dir.name, "homeassistant")
        self.assertEqual(stat.S_IMODE(os.stat(folder + "/token").st_mode), 0o600)
        with open(folder + "/settings.json") as fh:
            self.assertNotIn(TOKEN, fh.read())

    def test_the_token_does_not_follow_a_new_address(self):
        self.connect()
        store.update({"url": self.ha.url + "/lovelace"})
        self.assertEqual(store.token(), TOKEN)
        store.update({"url": "http://192.168.1.9:8123"})
        self.assertEqual(store.token(), "")

    def test_only_the_home_network(self):
        store.update({"url": "http://homeassistant.local:8123/"})
        self.assertEqual(store.get_settings()["url"], "http://homeassistant.local:8123")
        for bad in ("https://example.com", "http://8.8.8.8", "ftp://192.168.1.2",
                    "http://a:b@192.168.1.2"):
            with self.assertRaises(SettingsError):
                store.update({"url": bad})
        with self.assertRaises(SettingsError):
            store.update({"token": "two\nlines"})

    def test_damaged_settings_mean_off(self):
        self.connect(publish=True)
        for text in ("{", "[1]", '{"url": 4, "people": {"a": 3}, "publish": "yes"}'):
            with open(os.path.join(self.dir.name, "homeassistant/settings.json"), "w") as fh:
                fh.write(text)
            self.assertEqual(store.get_settings(), store.DEFAULTS)


class ConnectionTests(Base):
    def why(self):
        with self.assertRaises(client.HomeAssistantError) as got:
            client.check()
        self.assertNotIn(TOKEN, str(got.exception))
        return str(got.exception)

    def test_check(self):
        self.connect()
        self.assertEqual(client.check(), {"ok": True, "version": "2026.12.1", "name": "Home"})

    def test_plain_errors(self):
        store.update({"url": self.ha.url, "token": "wrong"})
        self.assertIn("refused the token", self.why())
        self.connect()
        for status, words in ((302, "somewhere else"), (404, "not as Home Assistant"),
                              (503, "starting"), (418, "error 418")):
            self.ha.fail = status
            self.assertIn(words, self.why())
        store.update({"url": "http://127.0.0.1:1"})
        self.assertIn("8123", self.why())
        store.update({"url": "http://no-such-thing.local", "token": TOKEN})
        with mock.patch("socket.getaddrinfo", side_effect=socket.gaierror()):
            self.assertIn("IP address", self.why())

    def test_devices_leave_out_services_that_are_not_places(self):
        self.connect()
        self.assertEqual([(s["id"], s["name"], s["phone"]) for s in client.notify_services()],
                         [("mobile_app_sams_iphone", "Sams iphone", True),
                          ("kitchen_speaker", "Kitchen speaker", False)])


class AlertTests(Base):
    def setUp(self):
        super().setUp()
        self.picture = os.path.join(self.dir.name, "clips", "c1.jpg")
        os.makedirs(os.path.dirname(self.picture))
        with open(self.picture, "wb") as fh:
            fh.write(b"jpeg")
        self.alert = dict.fromkeys(("kind", "camera_id", "clip_time", "tags", "summary"))
        self.alert.update(title="Hedgehog at House", message="A hedgehog.", camera="House",
                          clip_id="c1", picture_path=self.picture, url="/#/clip/c1",
                          priority="high")

    def send(self, user="u1"):
        asyncio.run(homeassistant.send_alert(self.alert, {"id": user}))

    def test_goes_to_what_that_person_picked(self):
        self.connect(app_url="https://192.168.1.5:9443")
        store.set_services("u1", ["mobile_app_sams_iphone", "kitchen_speaker"])
        store.set_services("u2", ["other"])
        self.send()
        sent = dict(self.ha.sent)
        self.assertEqual(set(sent), {"mobile_app_sams_iphone", "kitchen_speaker"})
        data = sent["mobile_app_sams_iphone"]["data"]
        self.assertTrue(data["image"].startswith("https://192.168.1.5:9443/alert-picture.jpg?key="))
        self.assertEqual(data["url"], "https://192.168.1.5:9443/#/clip/c1")
        self.assertEqual(data["tag"], "blink-c1")
        self.assertEqual(data["push"], {"interruption-level": "time-sensitive"})
        self.assertNotIn("data", sent["kitchen_speaker"])

    def test_a_later_camera_replaces_the_alert_on_phones_only(self):
        self.connect()
        store.set_services("u1", ["mobile_app_sams_iphone", "kitchen_speaker"])
        store.set_services("u2", ["kitchen_speaker"])
        self.assertTrue(homeassistant.replaces({"id": "u1"}))
        self.assertFalse(homeassistant.replaces({"id": "u2"}))
        self.alert.update(thread="abc", priority=3)
        self.send()
        self.alert.update(update=True, clip_id="c2", priority=2)
        self.ha.sent, first = [], dict(self.ha.sent)
        self.send()
        (service, message), = self.ha.sent
        self.assertEqual(service, "mobile_app_sams_iphone")
        self.assertEqual(message["data"]["tag"], first[service]["data"]["tag"])
        self.assertTrue(message["data"]["alert_once"])
        self.assertEqual(message["data"]["push"], {"interruption-level": "passive"})
        self.assertNotIn("push", first[service]["data"])

    def test_without_this_apps_address_there_is_no_picture_or_link(self):
        self.connect()
        store.set_services("u1", ["mobile_app_sams_iphone"])
        self.send()
        self.assertFalse({"image", "url"} & set(self.ha.sent[0][1]["data"]))

    def test_raises_when_nothing_was_sent(self):
        with self.assertRaisesRegex(client.HomeAssistantError, "not set up"):
            self.send()
        self.connect()
        with self.assertRaisesRegex(client.HomeAssistantError, "No device"):
            self.send()
        store.set_services("u1", ["gone", "kitchen_speaker"])
        self.ha.broken = {"gone"}
        self.send()         # one arrived, so sending again would repeat it
        self.ha.broken.add("kitchen_speaker")
        with self.assertRaisesRegex(client.HomeAssistantError, "could not send"):
            self.send()

    def test_a_link_opens_one_picture_for_a_while(self):
        self.connect(app_url="http://192.168.1.5:8090")
        link = pictures.link(self.picture, now=1000)
        key = link.split("key=")[1]
        self.assertEqual(pictures.open_link(key, now=1100), os.path.realpath(self.picture))
        self.assertIsNone(pictures.open_link(key, now=1001 + pictures.LINK_SECONDS))
        data, signature = key.split(".")
        for bad in ("", "x", key + "0", data[:-2] + "." + signature, "é.é", data + "."):
            self.assertIsNone(pictures.open_link(bad, now=1100), bad)

    def test_only_pictures_in_the_data_folder_get_a_link(self):
        self.connect(app_url="http://192.168.1.5:8090")
        for path in (store._path("token"), "/etc/hosts", self.picture + "x", None,
                     os.path.join(self.dir.name, "clips", "..", "..", "a.jpg")):
            self.assertIsNone(pictures.link(path), path)

    def test_the_link_works_without_signing_in_and_nothing_else_does(self):
        self.connect(app_url="http://192.168.1.5:8090")
        app = FastAPI()
        app.add_middleware(auth.AuthGateMiddleware)
        app.include_router(router.create_router())
        c = TestClient(app)
        link = pictures.link(self.picture).removeprefix("http://192.168.1.5:8090")
        with mock.patch.object(auth, "gate_active", return_value=True):
            got = c.get(link)
            self.assertEqual((got.status_code, got.content), (200, b"jpeg"))
            self.assertEqual(got.headers["content-type"], "image/jpeg")
            self.assertEqual(c.get("/alert-picture.jpg").status_code, 404)
            self.assertEqual(c.get("/api/homeassistant").status_code, 401)


class PublisherTests(Base):
    def setUp(self):
        super().setUp()
        self.pub = publisher.Publisher()
        self.pub.session, self.pub.clip_store = Session(), Clips()
        self.now = 1_800_000_000.0

    def step(self, later=60):
        self.now += later
        self.ha.calls.clear()
        self.pub.step(self.now)
        return [c for c in self.ha.calls if c[0] != "GET"]

    def test_nothing_until_turned_on(self):
        self.step()
        self.connect()
        self.step()
        self.assertEqual(self.ha.states, {})

    def test_states_units_and_classes(self):
        self.connect(publish=True)
        self.step()
        s = self.ha.states
        self.assertEqual(s["binary_sensor.blink_house_online"]["state"], "on")
        self.assertEqual(s["binary_sensor.blink_pear_tree_online"]["state"], "off")
        self.assertEqual(s["binary_sensor.blink_house_battery_low"]["state"], "on")
        percent = s["sensor.blink_pear_tree_battery"]
        self.assertEqual((percent["state"], percent["attributes"]["unit_of_measurement"]), ("80", "%"))
        warm = s["sensor.blink_house_temperature"]
        self.assertEqual((warm["state"], warm["attributes"]["device_class"],
                          warm["attributes"]["unit_of_measurement"]), ("6.0", "temperature", "°C"))
        self.assertEqual(s["sensor.blink_pear_tree_temperature"]["state"], "unknown")
        self.assertEqual(s["sensor.blink_house_last_clip"]["state"], "2026-12-30T18:00:00+00:00")
        # The newest clip has no tags yet, so the one before it speaks.
        self.assertEqual(s["sensor.blink_house_last_tags"]["state"], "hedgehog")
        self.assertEqual(s["sensor.blink_house_last_tags"]["attributes"]["clip_id"], "c1")
        self.assertLessEqual(len(s["sensor.blink_house_last_summary"]["state"]), 255)
        self.assertGreater(len(s["sensor.blink_house_last_summary"]["attributes"]["summary"]), 255)

    def test_only_changes_are_sent_until_it_restarts(self):
        self.connect(publish=True)
        self.step()
        self.assertEqual(self.step(), [])
        self.pub.session.cams[0]["temperature_c"] = 9
        self.assertEqual(self.step(), [("POST", "/api/states/sensor.blink_house_temperature")])
        self.ha.states.clear()          # what a restart does
        self.step()
        self.assertEqual(len(self.ha.states), 12)

    def test_signed_out_of_blink_is_not_shown_as_current(self):
        self.connect(publish=True)
        self.step()
        self.pub.session.cams = []
        self.step()
        self.assertEqual({s["state"] for s in self.ha.states.values()}, {"unavailable"})

    def test_waits_longer_each_time_and_recovers(self):
        self.connect(publish=True)
        self.ha.fail = 503
        waits = []
        for _ in range(7):
            self.step(self.pub._next - self.now + 1 if self.pub._next else 60)
            waits.append(round(self.pub._next - self.now))
        self.assertEqual(waits, [60, 120, 240, 480, 900, 900, 900])
        self.assertIn("starting", self.pub.status()["error"])
        self.step(10)
        self.assertEqual(self.ha.calls, [])
        self.ha.fail = None
        self.pub.nudge()
        self.step()
        self.assertIsNone(self.pub.status()["error"])
        self.assertTrue(self.ha.states)

    def test_turning_it_off_takes_the_sensors_away(self):
        self.connect(publish=True)
        self.step()
        store.update({"publish": False})
        self.step()
        self.assertEqual(self.ha.states, {})

    def test_clip_event(self):
        self.connect(publish=True, app_url="http://192.168.1.5:8090")
        self.step()
        clip = dict(Clips.clips[0])
        clip["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(self.now - 60))
        self.pub.clip_tagged(clip, {"tags": ["cat"], "summary": "A cat."}, now=self.now)
        self.step(1)
        name, data = self.ha.events[0]
        self.assertEqual(name, "blink_clip")
        self.assertEqual((data["camera"], data["camera_id"], data["clip_id"], data["tags"],
                          data["summary"], data["recent"], data["url"]),
                         ("House", "11", "c2", ["cat"], "A cat.", True,
                          "http://192.168.1.5:8090/#/clip/c2"))
        self.pub.clip_tagged(Clips.clips[1], {"tags": []}, now=self.now)
        self.step(1)
        self.assertFalse(self.ha.events[1][1]["recent"])

    def test_an_event_kept_too_long_is_dropped(self):
        self.connect(publish=True)
        self.ha.fail = 500
        self.step()
        self.pub.clip_tagged(Clips.clips[0], {"tags": []}, now=self.now)
        self.ha.fail = None
        self.step(publisher.EVENT_KEPT_SECONDS + 60)
        self.assertEqual(self.ha.events, [])
        self.assertTrue(self.ha.states)

    def test_the_thread_starts_wakes_and_stops(self):
        self.connect(publish=True)
        self.pub.start(Session(), Clips())
        try:
            for _ in range(100):
                if len(self.ha.states) == 12:
                    break
                time.sleep(0.05)
            self.assertEqual(len(self.ha.states), 12)
        finally:
            self.pub.stop()
            self.pub._thread.join(3)
        self.assertFalse(self.pub._thread.is_alive())


class ApiTests(Base):
    def setUp(self):
        super().setUp()
        self.app = FastAPI()
        self.app.include_router(router.create_router())
        self.app.dependency_overrides[auth.require_admin] = lambda: {}
        self.app.dependency_overrides[router._me] = lambda: {"id": "u1"}
        self.client = TestClient(self.app)

    def test_the_token_is_never_sent_back_or_logged(self):
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger().debug("start")
            got = self.client.put("/api/homeassistant", json={"url": self.ha.url, "token": TOKEN})
            self.assertTrue(got.json()["token_saved"])
            texts = [got.text, self.client.get("/api/homeassistant").text,
                     self.client.post("/api/homeassistant/test").text,
                     self.client.put("/api/homeassistant", json={"token": TOKEN + " x"}).text]
        for text in texts + logs.output:
            self.assertNotIn(TOKEN, text)

    def test_admin_only(self):
        def refuse():
            raise HTTPException(403, "Admin access required.")
        self.app.dependency_overrides[auth.require_admin] = refuse
        self.assertEqual(self.client.put("/api/homeassistant", json={}).status_code, 403)
        self.assertEqual(self.client.post("/api/homeassistant/test").status_code, 403)

    def test_picking_devices(self):
        c = self.client
        self.assertFalse(c.get("/api/homeassistant/devices").json()["available"])
        self.connect()
        self.assertEqual(len(c.get("/api/homeassistant/devices").json()["devices"]), 2)
        put = lambda *s: c.put("/api/homeassistant/devices", json={"services": s})
        self.assertEqual(put("nope").status_code, 400)
        self.assertEqual(put("mobile_app_sams_iphone").json()["mine"], ["mobile_app_sams_iphone"])
        self.assertTrue(c.post("/api/homeassistant/devices/test").json()["sent"])
        self.assertEqual(self.ha.sent[0][1]["title"], "BlinkLocal test alert")
        self.ha.fail = 500
        self.assertEqual(put().json()["mine"], [])
        self.assertEqual(c.post("/api/homeassistant/devices/test").status_code, 502)


if __name__ == "__main__":
    unittest.main()
