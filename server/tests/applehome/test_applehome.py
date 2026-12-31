"""Apple Home, server side: the token, what the bridge may do, what it is
told, and that no live view is left running. No Blink, no bridge.

Run from server/:  python -m unittest tests.applehome.test_applehome
"""

import asyncio
import os
import stat
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import auth
from app.arming import service as arming
from app.clips import index
from app.liveview import manager as live_manager
from app.liveview.manager import LiveViewError, LiveViewManager
from app.applehome import bridge, live, snapshots, store
from app.applehome.router import create_router
from app.applehome.service import OtherBridge, Service

CAMS = [
    {"camera_id": "11", "name": "Front", "camera_type": "outdoor", "online": True,
     "battery": "ok", "temperature_c": 4.44},
    {"camera_id": "22", "name": "Back", "camera_type": "outdoor", "online": False,
     "battery": None, "temperature_c": None},
]


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


class FakeSession:
    def __init__(self, cams=CAMS):
        self.cams = cams

    def camera_list(self):
        return [dict(c) for c in self.cams]


class FakeController:
    def __init__(self):
        self.asked = []
        self.fail = None

    def system_targets(self):
        return ["system:5"]

    def _find(self, target):
        return object(), "Home", False

    def _note(self, target, armed):
        return {"waiting": False, "want": None, "error": None}

    def start(self, target, want, who, source="manual"):
        if self.fail:
            raise self.fail
        self.asked.append((target, want, who))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        env = mock.patch.dict(os.environ, {"DATA_DIR": self.dir})
        env.start()
        self.addCleanup(env.stop)
        self.controller = FakeController()
        self.manager = mock.Mock()
        self.manager.start_shared.return_value = 7
        self.manager.session_info.return_value = {"state": "connecting", "error": None}
        self.service = Service()
        self.service.start(FakeSession(), None, self.controller,
                           live.HomeLive(self.manager))
        self.addCleanup(self.service.stop)
        self.service._started = time.time() - 3600
        store.see_cameras(CAMS)
        store.update({"enabled": True})


class StoreTest(Base):
    def test_only_the_hash_is_kept_and_a_new_token_replaces_the_old(self):
        first = store.make_token()
        self.assertTrue(store.token_ok(first))
        path = os.path.join(self.dir, "applehome", "token.json")
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn(first, fh.read())
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)
        second = store.make_token()
        self.assertFalse(store.token_ok(first))
        self.assertTrue(store.token_ok(second))
        store.cancel_token()
        self.assertFalse(store.token_ok(second))
        self.assertFalse(store.token_ok(""))

    def test_a_damaged_file_reads_as_off(self):
        with open(os.path.join(self.dir, "applehome", "settings.json"), "w") as fh:
            fh.write("{oops")
        self.assertFalse(store.get_settings()["enabled"])

    def test_arming_is_off_until_turned_on(self):
        self.assertFalse(store.get_settings()["arming"])


class StateTest(Base):
    def test_unknown_values_are_not_made_up(self):
        front, back = self.service.state()["cameras"]
        self.assertEqual((front["online"], front["battery_low"], front["temperature_c"]),
                         (True, False, 4.4))
        self.assertEqual((back["online"], back["battery_low"], back["temperature_c"]),
                         (False, None, None))

    def test_a_hidden_camera_is_left_out_and_off_says_nothing_else(self):
        store.update({"cameras": {"22": False}})
        self.assertEqual([c["id"] for c in self.service.state()["cameras"]], ["11"])
        store.update({"enabled": False})
        self.assertEqual(self.service.state(), {"enabled": False})

    def test_signed_out_keeps_the_cameras_but_not_online(self):
        self.service.session = FakeSession([])
        cameras = self.service.state()["cameras"]
        self.assertEqual([c["name"] for c in cameras], ["Front", "Back"])
        self.assertFalse(any(c["online"] for c in cameras))

    def test_systems_only_when_arming_is_on(self):
        self.assertEqual(self.service.state()["systems"], [])
        store.update({"arming": True})
        self.assertEqual(self.service.state()["systems"],
                         [{"id": "5", "name": "Home", "armed": False, "want": False}])


class EventTest(Base):
    def told(self, cursor):
        return self.service.events_after(cursor)[0]

    def test_motion_counts_once_and_old_motion_never(self):
        _, cursor = self.service.events_after(None)
        now = time.time()
        found = {"camera": "Front", "clips": [{"time": iso(now - 20), "on_drive": False}]}
        self.service.motion(found)
        self.service.motion(found)
        self.service.motion({"camera": "Front", "clips": [{"time": iso(now - 1200)}]})
        self.service.motion({"camera": "Unknown", "clips": [{"time": iso(now)}]})
        events = self.told(cursor)
        self.assertEqual([(e["type"], e["camera_id"]) for e in events], [("motion", "11")])

    def test_clips_listed_again_after_a_restart_are_not_news(self):
        _, cursor = self.service.events_after(None)
        self.service._started = time.time()
        self.service.motion({"camera": "Front",
                             "clips": [{"time": iso(time.time() - 300)}]})
        self.assertEqual(self.told(cursor), [])

    def test_motion_with_no_time_is_limited(self):
        _, cursor = self.service.events_after(None)
        for _ in range(3):
            self.service.motion({"camera": "Front", "clips": []})
        self.assertEqual(len(self.told(cursor)), 1)

    def test_a_subject_sensor(self):
        store.add_sensor("person", "11")
        _, cursor = self.service.events_after(None)
        clip = {"camera": "Front", "timestamp": iso(time.time() - 60)}
        self.service.clip_tagged(clip, {"tags": ["cat"]})
        self.service.clip_tagged({**clip, "camera": "Back"}, {"tags": ["person"]})
        self.service.clip_tagged({**clip, "timestamp": iso(time.time() - 7200)},
                                 {"tags": ["person"]})
        self.assertEqual(self.told(cursor), [])
        self.service.clip_tagged(clip, {"tags": ["person"]})
        self.assertEqual([e["type"] for e in self.told(cursor)], ["subject"])

    def test_a_cursor_from_before_a_restart_starts_from_now(self):
        self.service.motion({"camera": "Front", "clips": []})
        self.assertEqual(self.told("old:0"), [])

    def test_the_clip_index_passes_motion_on(self):
        heard = []
        sync = mock.Mock(motion={"Front": True, "Back": False},
                         last_records={"Front": [{"time": "t", "clip": "x"}]})
        with mock.patch.object(index, "_sync_modules", return_value=[sync]), \
                mock.patch.object(index, "motion_listeners",
                                  [mock.Mock(side_effect=ValueError), heard.append]):
            index._note_detections(None)
        self.assertEqual(heard, [{"camera": "Front",
                                  "clips": [{"time": "t", "on_drive": False}]}])


class BridgeTest(Base):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(bridge.create_router(self.service))
        self.client = TestClient(app)
        self.token = store.make_token()
        self.head = {"Authorization": f"Bearer {self.token}"}
        for name in ("WAIT_SECONDS", "LOOK_SECONDS"):
            p = mock.patch.object(bridge, name, 0.05)
            p.start()
            self.addCleanup(p.stop)

    def sync(self, instance="a", place="p", report=None, **more):
        return self.client.post("/applehome-bridge/sync", headers=self.head, json={
            "instance": instance, "place": place,
            "report": {"host": "pi", **(report or {})}, **more})

    def test_every_route_needs_the_token(self):
        for method, path in (("GET", "check"), ("POST", "sync"), ("POST", "bye"),
                             ("GET", "snapshot/11"), ("POST", "live"),
                             ("POST", "live/x/keep"), ("GET", "live/x/stream"),
                             ("DELETE", "live/x"), ("PUT", "systems/5")):
            for head in ({}, {"Authorization": "Bearer bah_wrong"}):
                r = self.client.request(method, f"/applehome-bridge/{path}", headers=head)
                self.assertEqual(r.status_code, 401, path)
        self.assertEqual(
            {r.path for r in bridge.create_router(self.service).routes},
            {f"/applehome-bridge/{p}" for p in (
                "check", "sync", "bye", "snapshot/{camera_id}", "live",
                "live/{view}/keep", "live/{view}/stream", "live/{view}",
                "systems/{network_id}")})

    def test_sync_sends_the_state_once_then_only_what_is_new(self):
        first = self.sync().json()
        self.assertEqual(len(first["state"]["cameras"]), 2)
        self.service.motion({"camera": "Front", "clips": []})
        again = self.sync(cursor=first["cursor"], digest=first["digest"]).json()
        self.assertIsNone(again["state"])
        self.assertEqual(len(again["events"]), 1)
        last = self.sync(cursor=again["cursor"], digest=again["digest"]).json()
        self.assertEqual(last["events"], [])

    def test_a_second_copy_is_refused_but_a_restart_is_not(self):
        self.assertEqual(self.sync("a", "p").status_code, 200)
        r = self.sync("b", "elsewhere")
        self.assertEqual(r.status_code, 409)
        self.assertIn("pi", r.json()["detail"])
        self.assertEqual(self.sync("c", "p").status_code, 200)
        with self.assertRaises(OtherBridge):
            self.service.reported("b", "elsewhere", {})
        self.service.reported("b", "elsewhere", {}, now=time.time() + 60)

    def test_a_clean_stop_lets_another_copy_in_at_once(self):
        self.sync("a", "p")
        self.client.post("/applehome-bridge/bye", headers=self.head, json={"instance": "a"})
        self.assertEqual(self.sync("b", "elsewhere").status_code, 200)

    def test_arming_needs_the_switch(self):
        url = "/applehome-bridge/systems/5"
        r = self.client.put(url, headers=self.head, json={"armed": True})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.controller.asked, [])
        store.update({"arming": True})
        self.assertEqual(self.client.put(url, headers=self.head,
                                         json={"armed": True}).status_code, 202)
        self.assertEqual(self.controller.asked, [("system:5", True, "Apple Home")])
        self.controller.fail = arming.Waiting("Still waiting")
        self.assertEqual(self.client.put(url, headers=self.head,
                                         json={"armed": False}).status_code, 409)

    def test_a_snapshot_is_a_saved_picture_of_a_chosen_camera(self):
        with mock.patch.object(snapshots, "newest", return_value="/x.jpg") as newest, \
                mock.patch.object(snapshots, "resized", return_value=b"jpg") as resized:
            r = self.client.get("/applehome-bridge/snapshot/11?w=99999&h=1",
                                headers=self.head)
            self.assertEqual((r.status_code, r.content), (200, b"jpg"))
            resized.assert_called_once_with("/x.jpg", 1920, 64)
            store.update({"cameras": {"11": False}})
            newest.reset_mock()
            self.assertEqual(self.client.get("/applehome-bridge/snapshot/11",
                                             headers=self.head).status_code, 404)
            newest.assert_not_called()

    def test_live_view_of_a_hidden_camera_or_when_busy_is_refused(self):
        ask = lambda cam: self.client.post(  # noqa: E731
            "/applehome-bridge/live", headers=self.head,
            json={"view": "v1", "camera_id": cam})
        self.assertEqual(ask("99").status_code, 404)
        self.manager.start_shared.assert_not_called()
        self.manager.start_shared.side_effect = LiveViewError("another camera is being watched")
        self.assertEqual(ask("11").status_code, 409)


class AdminTest(Base):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(create_router(self.service))
        self.app, self.client = app, TestClient(app)

    def test_members_are_refused(self):
        for method, path in (("GET", ""), ("PUT", ""), ("POST", "/token"),
                             ("DELETE", "/token"), ("POST", "/pairing"),
                             ("POST", "/sensors"), ("DELETE", "/sensors/x")):
            r = self.client.request(method, f"/api/applehome{path}")
            self.assertIn(r.status_code, (401, 403), path)

    def test_the_pairing_code_is_only_shown_on_request_and_never_once_paired(self):
        self.app.dependency_overrides[auth.require_admin] = lambda: {"role": "admin"}
        code = {"code": "482-91-637", "uri": "X-HM://0023ABCDEFGH1"}
        self.assertEqual(self.client.post("/api/applehome/pairing").status_code, 409)
        self.service.reported("a", "p", {"host": "pi", "paired": False, "setup": code})
        self.assertNotIn("482-91-637", self.client.get("/api/applehome").text)
        self.assertEqual(self.client.post("/api/applehome/pairing").json(), code)
        self.service.reported("a", "p", {"host": "pi", "paired": True})
        self.assertEqual(self.client.post("/api/applehome/pairing").status_code, 409)
        for folder, _, names in os.walk(self.dir):
            for name in names:
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    self.assertNotIn("482-91-637", fh.read())

    def test_cancelling_the_token_ends_live_views(self):
        self.app.dependency_overrides[auth.require_admin] = lambda: {"role": "admin"}
        self.client.post("/api/applehome/token")
        self.service.live.open("v1", "11")
        self.client.delete("/api/applehome/token")
        self.manager.release.assert_called_once_with(7, "home")

    def test_a_sensor_can_be_added_once_and_removed(self):
        self.app.dependency_overrides[auth.require_admin] = lambda: {"role": "admin"}
        r = self.client.post("/api/applehome/sensors",
                             json={"subject": "person", "camera_id": "11"})
        self.assertEqual(r.json()["sensors"][0]["name"], "Person at Front")
        self.assertEqual(self.client.post("/api/applehome/sensors", json={
            "subject": "person", "camera_id": "11"}).status_code, 400)
        sensor = r.json()["sensors"][0]["id"]
        self.assertEqual(self.client.delete(
            f"/api/applehome/sensors/{sensor}").json()["sensors"], [])


class LiveLeaseTest(Base):
    def test_a_quiet_bridge_loses_its_live_view(self):
        views = self.service.live
        views.open("v1", "11")
        views.expire(time.monotonic() + live.KEEP_SECONDS - 1)
        self.manager.release.assert_not_called()
        views.expire(time.monotonic() + live.KEEP_SECONDS + 1)
        self.manager.release.assert_called_once_with(7, "home")

    def test_two_views_of_one_camera_share_and_the_last_one_ends_it(self):
        views = self.service.live
        views.open("v1", "11")
        views.open("v2", "11")
        views.end("v1", "test")
        self.manager.release.assert_not_called()
        views.end("v2", "test")
        self.manager.release.assert_called_once()

    def test_taken_over_by_the_app(self):
        views = self.service.live
        views.open("v1", "11")
        self.manager.session_info.return_value = None
        self.assertEqual(views.keep("v1")["state"], "ended")
        self.assertIn("another camera", views.keep("v1")["error"])

    def test_the_stream_closing_ends_the_view(self):
        views = self.service.live
        self.manager.session_info.return_value = {"state": "streaming", "error": None}

        def attach(viewer, token):
            viewer.offer(b"G" * 188)
            return True
        self.manager.add_viewer.side_effect = attach

        async def go():
            async def here():
                return False
            views.open("v1", "11")
            stream = views.stream("v1", here)
            self.assertEqual(await stream.__anext__(), b"G" * 188)
            await stream.aclose()
            for _ in range(50):
                if not views.count():
                    return
                await asyncio.sleep(0.02)
        asyncio.run(go())
        self.assertEqual(views.count(), 0)
        self.manager.unsubscribe_viewer.assert_called_once()
        self.manager.release.assert_called_once_with(7, "home")


class SharedSessionTest(unittest.TestCase):
    """The app's own session manager, with a camera that just stays on."""

    def setUp(self):
        self.manager = LiveViewManager(mock.Mock())

        def run(camera_id, token):
            self.manager._session["state"] = "streaming"
            stop = self.manager._stop
            stop.wait(10)
            self.manager._end_session(token, "stopped")
        for p in (mock.patch.object(self.manager, "_run", run),
                  mock.patch.object(live_manager.blink_client, "session", FakeSession())):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.manager.stop)

    def ended(self):
        until = time.time() + 3
        while time.time() < until:
            if not self.manager.has_session():
                return True
            time.sleep(0.02)
        return False

    def test_home_never_replaces_another_camera(self):
        self.manager.start("11")
        with self.assertRaises(LiveViewError):
            self.manager.start_shared("22", "home")
        self.assertEqual(self.manager.status()["session"]["camera_id"], "11")

    def test_home_leaving_does_not_stop_a_person_in_the_app(self):
        self.manager.start("11")
        token = self.manager.start_shared("11", "home")
        self.manager.release(token, "home")
        time.sleep(0.1)
        self.assertTrue(self.manager.has_session())

    def test_home_leaving_stops_its_own_session(self):
        token = self.manager.start_shared("11", "home")
        self.manager.release(token, "home")
        self.assertTrue(self.ended())

    def test_a_person_joining_keeps_it_open(self):
        token = self.manager.start_shared("11", "home")
        self.manager.start("11")
        self.manager.release(token, "home")
        time.sleep(0.1)
        self.assertTrue(self.manager.has_session())

    def test_the_app_can_replace_homes_camera(self):
        token = self.manager.start_shared("11", "home")
        self.manager.start("22")
        self.assertIsNone(self.manager.session_info(token))
        self.manager.release(token, "home")         # too late to matter
        self.assertTrue(self.manager.has_session())

    def test_holders_stay_out_of_the_answer(self):
        self.manager.start("11")
        self.assertNotIn("holders", self.manager.status()["session"])

    def test_two_at_once_open_one_session(self):
        tokens = []
        threads = [threading.Thread(target=lambda: tokens.append(
            self.manager.start_shared("11", "home"))) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(set(tokens)), 1)


if __name__ == "__main__":
    unittest.main()
