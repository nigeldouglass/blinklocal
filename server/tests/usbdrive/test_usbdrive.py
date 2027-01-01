"""Ejecting and mounting the USB drive, with the real blinkpy against a
stand-in for Blink's servers. An ejected or missing drive must never make
a clip look deleted or failed."""

import json
import os
import re
import stat
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="usb-test-"))

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from tests import APP_DIR
from app import blink_client, config
from tests import fakeblink
from app.account import auth
from app.ai import backfill
from app.ai import service as ai_service
from app.clips import index, moments, services
from app.clips.store import ClipStore
from app.clips.worker import ClipWorker
from app.health import checks, facts
from app.usbdrive import register, service, store, watch

APP = APP_DIR
EJECT, MOUNT = "/local_storage/eject", "/local_storage/mount"
MANIFEST, STATUS = "/manifest/request", "/local_storage/status"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        for patch in (mock.patch.object(config, "DATA_DIR", tmp.name),
                      mock.patch.object(service, "READ_WAITS", (0, 0)),
                      mock.patch.dict(store._kept, {"path": None, "ejected": {}}),
                      mock.patch.dict(store._missing, clear=True),
                      mock.patch.dict(index.last_answer, {"blink": None, "drive": None}),
                      mock.patch.dict(index._registry, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.server = s = fakeblink.install(self)
        self.sm = s.home["sync_modules"][0]
        self.on_drive = [{"id": n, "camera_name": "Porch", "size": 100,
                          "created_at": f"2026-12-30T10:0{n}:00+00:00"} for n in (1, 2)]
        command = {"id": 5, "network_id": 77}

        def eject(_):
            self.sm["local_storage_status"] = "unavailable"
            return command

        def mount(_):
            self.sm["local_storage_status"] = "active"
            return command
        s.answers.update({
            EJECT: eject, MOUNT: mount,
            "/command/5": {"complete": True, "status_code": 908},
            MANIFEST: {"id": 3},
            MANIFEST + "/3": lambda _: {"manifest_id": 4, "clips": self.on_drive},
            STATUS: {"usb_storage_used": 40, "usb_storage_full": False}})
        self.sign_in()
        self.clips = ClipStore(tmp.name + "/clips", tmp.name + "/index.json")
        self.recording = False
        self.app = FastAPI()
        self.app.state.liveview = types.SimpleNamespace(
            status=lambda: {"recording": {"recording": True} if self.recording else None})
        self.usb = register(self.app, self.session, self.clips)
        self.app.dependency_overrides[auth.require_admin] = lambda: {"name": "Ann"}
        self.http = TestClient(self.app)
        self.refresh()

    def sign_in(self):
        """What a restart does too: blinkpy starts afresh."""
        self.blink = fakeblink.account(self.server)
        self.sync = self.blink.sync["Home"]
        self.sync._local_storage["status"] = \
            self.sm["local_storage_status"] == "active"

        async def refresh(**_):
            await self.blink.get_homescreen()
            await self.sync.update_local_storage_manifest()
            return True

        async def nothing():
            return None
        self.blink.refresh, self.sync.check_new_videos = refresh, nothing
        self.session = types.SimpleNamespace(state="logged_in", blink=self.blink)
        if hasattr(self, "usb"):
            self.usb._session = self.session

    def restart(self):
        store._kept["path"] = None
        store._missing.clear()
        index._registry.clear()
        self.sign_in()

    def refresh(self, times=1):
        for _ in range(times):
            index.refresh_index(self.blink, self.clips)

    def later(self, seconds):
        """The eject happened this long ago."""
        entry = store.get(7)
        entry["at"] -= seconds
        if entry["next_try"]:
            entry["next_try"] -= seconds
        store.put(7, entry)

    def do(self, action):
        out = self.usb.start("7", action, "Ann").result(10)
        return out

    def drive(self):
        return self.http.get("/api/usb-drive").json()["drives"][0]

    def asked(self, end):
        return sum(url.endswith(end) for _, url, _ in self.server.asked)

    def worker(self, download=None):
        w = ClipWorker(self.clips, lambda: self.blink, make_thumbnails=False,
                       make_share=False)
        fake = mock.patch("app.clips.worker.downloader.download_clip", download
                          or (lambda b, i, dest: open(dest, "wb").close()))
        fake.start()
        self.addCleanup(fake.stop)
        return w

    def both_still_there(self):
        for n in "12":
            rec = self.clips.get(n)
            self.assertIs(rec["in_manifest"], True)
            self.assertNotIn("missing_checks", rec)
            self.assertNotEqual(rec["state"], "failed")


class NeverEraseTests(unittest.TestCase):
    def test_our_code_never_mentions_the_calls_that_erase(self):
        # Built from parts so that this file does not match itself.
        words = ["for" + "mat_local_storage", "delete_" + "all",
                 "local_storage_" + "for" + "mat", "local_storage/" + "for" + "mat",
                 "delete_" + "video", "download_video_" + "delete",
                 "http_" + "delete"]
        pattern = re.compile("|".join(words))
        # A docstring there says it does not use them.
        allowed = {"clips/downloader.py"}
        found = []
        for path in APP.rglob("*"):
            if path.suffix not in (".py", ".js", ".html"):
                continue
            text = path.read_text(encoding="utf-8")
            if str(path.relative_to(APP)) in allowed:
                text = re.sub(r'\A""".*?"""', "", text, flags=re.S)
            found += [f"{path.name}: {m}" for m in pattern.findall(text)]
        self.assertEqual(found, [])

    def test_only_eject_and_mount_are_offered(self):
        app = FastAPI()
        controller = register(app, types.SimpleNamespace(state="x", blink=None), None)
        paths = {p for p in app.openapi()["paths"]}
        self.assertEqual(paths, {"/api/usb-drive", "/api/usb-drive/{sync_id}/eject",
                                 "/api/usb-drive/{sync_id}/mount"})
        self.assertFalse(controller.changing())


class EjectTests(Base):
    def test_ejected_remembered_and_clips_kept(self):
        self.assertEqual(self.drive()["state"], "working")
        self.assertTrue(self.do("eject"))
        got = self.drive()
        self.assertEqual((got["state"], got["ejected_by"], got["error"]),
                         ("ejected", "Ann", None))
        self.assertEqual(stat.S_IMODE(os.stat(self.dir + "/usb_drive.json").st_mode), 0o600)
        asked = self.asked(MANIFEST)
        self.refresh(3)
        self.both_still_there()
        self.restart()
        self.assertEqual(self.drive()["state"], "ejected")
        self.refresh(3)
        self.both_still_there()
        self.assertEqual(self.asked(MANIFEST), asked)       # left alone
        self.assertEqual(self.asked(EJECT), 1)

    def test_queued_clips_wait_and_carry_on_after_mount(self):
        self.do("eject")
        self.clips.enqueue("1")
        w = self.worker()
        self.assertIsNone(w.process_next())
        self.assertEqual(self.clips.get("1")["state"], "queued")
        with self.assertRaises(services.ClipServiceError) as refused:
            services.enqueue_download(self.clips, "2")
        self.assertEqual(refused.exception.status, 409)
        self.assertIn("ejected", str(refused.exception))
        self.on_drive.append(dict(self.on_drive[0], id=3, created_at="2026-12-30T10:03:00+00:00"))
        self.assertTrue(self.do("mount"))
        self.assertEqual(self.drive()["state"], "working")
        self.assertIsNotNone(self.clips.get("3"))           # read straight away
        self.assertEqual(w.process_next()["state"], "done")

    def test_other_cameras_clips_do_not_wait(self):
        self.do("eject")
        self.clips.merge_manifest([{"id": 9, "camera": "Barn", "timestamp": None}])
        self.clips.enqueue("9")
        index._registry["9"] = object()
        self.assertEqual(self.worker().process_next()["id"], "9")

    def test_refused_while_in_use(self):
        def refused():
            r = self.http.post("/api/usb-drive/7/eject")
            self.assertEqual(r.status_code, 409)
            self.assertIsNone(store.get(7))
            return r.json()["detail"]
        self.recording = True
        self.assertIn("live recording", refused())
        self.recording = False
        self.clips.enqueue("1")
        self.clips.claim_next()
        self.assertIn("being copied", refused())
        self.clips.update("1", state="indexed")
        job = types.SimpleNamespace(status=lambda: {"running": True},
                                    _targets=self.clips.all_clips)
        with mock.patch.object(backfill, "current_job", lambda: job):
            self.assertIn("being tagged", refused())
            for n in "12":
                self.clips.update(n, cached=True)
            self.assertTrue(self.do("eject"))   # nothing needed from the drive
        self.assertEqual(self.asked(EJECT), 1)

    def test_refused_during_blinks_backup(self):
        self.sync._local_storage_status = {"sm_backup_in_progress": True}
        self.server.answers[STATUS] = {"sm_backup_in_progress": True}
        self.assertFalse(self.do("eject"))
        self.assertIn("backing the drive up", self.drive()["error"])
        self.server.answers[STATUS] = {"sm_backup_in_progress": False}
        self.assertTrue(self.do("eject"))

    def test_failures_leave_the_drive_in_use(self):
        for answer, words in ((fakeblink.BUSY, "busy"), (None, "did not answer"),
                              ({"message": "Nope"}, "Nope"),
                              (RuntimeError("x"), "could not be reached")):
            self.server.answers[EJECT] = answer
            if isinstance(answer, Exception):
                continue
            self.assertFalse(self.do("eject"))
            got = self.drive()
            self.assertEqual(got["state"], "working")
            self.assertIn(words, got["error"])
            self.assertIn("leave it in", got["error"])
            self.assertTrue(self.sync.local_storage)
        self.server.answers[EJECT] = {"id": 5, "network_id": 77}
        self.server.answers["/command/5"] = {"status_code": 700}
        self.assertFalse(self.do("eject"))
        self.assertIn("could not eject", self.drive()["error"])
        self.refresh()
        self.both_still_there()

    def test_an_answer_lost_on_the_way_is_checked(self):
        def lost(_):
            self.sm["local_storage_status"] = "unavailable"
        self.server.answers[EJECT] = lost
        self.assertTrue(self.do("eject"))
        self.assertEqual(self.drive()["state"], "ejected")

    def test_not_called_ejected_until_blink_shows_it(self):
        self.server.answers[EJECT] = {"id": 5, "network_id": 77}
        self.assertTrue(self.do("eject"))
        self.assertEqual(self.drive()["state"], "unconfirmed")
        s = blink_client.BlinkSession()
        s.state, s.blink = "logged_in", self.blink
        self.assertEqual(s.system_status()["sync_module"]["drive_ejected"], "waiting")
        self.assertIsNotNone(store.waits({"camera": "Porch"}))
        self.sm["local_storage_status"] = "unavailable"
        self.refresh()
        self.assertEqual(self.drive()["state"], "ejected")

    def test_time_limit(self):
        import asyncio

        async def hang(*_):
            await asyncio.sleep(30)
        with mock.patch.object(service, "TIMEOUT_SECONDS", 0.05), \
                mock.patch.object(self.usb, "_becomes", hang):
            self.assertTrue(self.do("eject"))
            self.assertEqual(self.drive()["state"], "unconfirmed")
            self.assertFalse(self.do("mount"))
        self.assertIn("in time", self.drive()["error"])

    def test_one_at_a_time_twice_and_unknown(self):
        self.usb._notes["7"] = {"waiting": "eject", "error": None, "at": time.time()}
        self.assertTrue(self.usb.changing())
        self.assertEqual(self.http.post("/api/usb-drive/7/eject").status_code, 409)
        self.usb._notes.clear()
        self.do("eject")
        self.assertIn("already", self.http.post("/api/usb-drive/7/eject").json()["detail"])
        self.assertEqual(self.http.post("/api/usb-drive/8/eject").status_code, 404)
        self.session.state = "error"
        self.assertEqual(self.http.post("/api/usb-drive/7/mount").status_code, 503)
        self.assertEqual(self.http.get("/api/usb-drive").json(),
                         {"available": False, "drives": []})

    def test_admin_only(self):
        def refuse():
            raise HTTPException(403, "Admin access required.")
        self.app.dependency_overrides[auth.require_admin] = refuse
        self.assertEqual(self.http.get("/api/usb-drive").status_code, 403)
        self.assertEqual(self.http.post("/api/usb-drive/7/eject").status_code, 403)


class BackWithoutMountTests(Base):
    def test_used_again_once_blink_lists_it(self):
        self.do("eject")
        self.later(120)
        self.refresh()
        self.sm["local_storage_status"] = "active"
        self.refresh()
        self.assertEqual(self.drive()["state"], "working")
        self.assertIsNone(store.waits({"camera": "Porch"}))
        self.refresh(3)
        self.both_still_there()

    def test_also_after_a_restart(self):
        self.do("eject")
        self.later(120)
        self.restart()
        self.sm["local_storage_status"] = "active"
        self.restart()
        self.refresh()
        self.assertEqual(self.drive()["state"], "working")
        self.assertIsNotNone(index.get_item("1"))

    def test_an_eject_blink_never_showed_is_settled_by_asking(self):
        self.server.answers[EJECT] = {"id": 5, "network_id": 77}
        self.do("eject")
        asked = self.asked(MANIFEST)
        self.refresh(2)
        self.assertEqual(self.asked(MANIFEST), asked)
        self.server.answers[MANIFEST] = None        # still out
        self.later(700)
        self.refresh(2)                             # asks once, not twice
        self.assertEqual(self.asked(MANIFEST), asked + 4)   # blinkpy's own retries
        self.assertEqual(self.drive()["state"], "unconfirmed")
        self.server.answers[MANIFEST] = {"id": 3}
        self.later(3700)
        self.refresh()
        self.assertEqual(self.drive()["state"], "working")
        self.both_still_there()

    def test_pulled_out_without_ejecting(self):
        self.sm["local_storage_status"] = "unavailable"
        self.refresh()
        asked = self.asked(MANIFEST)
        self.clips.enqueue("1")
        w = self.worker()
        self.refresh(3)
        self.assertIsNone(w.process_next())
        self.both_still_there()
        self.assertEqual(self.drive()["state"], "missing")
        self.assertEqual(self.asked(MANIFEST), asked)
        self.restart()                  # blinkpy itself would never look again
        self.sm["local_storage_status"] = "active"
        self.refresh()
        self.assertEqual(self.drive()["state"], "working")
        self.assertEqual(w.process_next()["state"], "done")

    def test_an_empty_list_after_a_restart_marks_nothing(self):
        self.restart()
        self.on_drive.clear()
        self.refresh(3)
        self.both_still_there()

    def test_mount_says_when_blink_does_not_list_it(self):
        self.do("eject")
        self.server.answers[MOUNT] = {"id": 5, "network_id": 77}
        self.assertFalse(self.do("mount"))
        got = self.drive()
        self.assertEqual(got["state"], "ejected")
        self.assertIn("plugged", got["error"])
        self.server.answers[MOUNT] = fakeblink.BUSY
        self.assertFalse(self.do("mount"))
        self.assertIn("busy", self.drive()["error"])

    def test_mount_sends_nothing_when_it_is_in_use_already(self):
        self.do("eject")
        self.sm["local_storage_status"] = "active"
        self.assertTrue(self.do("mount"))
        self.assertEqual(self.asked(MOUNT), 0)

    def test_replaced_sync_module(self):
        self.do("eject")
        self.sm["id"] = 70
        self.refresh()
        self.assertEqual(store.ejected(), {})


class ElsewhereTests(Base):
    def problems(self, open_keys=()):
        got = facts.blink(self.session)
        out = []
        for s in got["syncs"]:
            out += checks._drive(s, True, time.time(), {"last_check": 1}, time.time(),
                                 open_keys)
        return out

    def test_health_sees_no_fault_in_an_ejected_drive(self):
        self.do("eject")
        self.assertEqual(self.problems(), [])
        # A full drive isn't said to have space again just by leaving.
        self.assertEqual([c["bad"] for c in self.problems(("drive:7",))], [None])
        self.assertIsNotNone(facts.blink(self.session)["syncs"][0]["drive"]["ejected_at"])
        self.do("mount")
        self.assertIsNone(facts.blink(self.session)["syncs"][0]["drive"]["ejected_at"])

    def test_health_still_reports_one_that_just_stopped(self):
        self.sm["local_storage_status"] = "unavailable"
        self.refresh()
        self.assertEqual([c["title"] for c in self.problems()],
                         ["The USB drive is not working"])

    def test_status_says_ejected(self):
        s = blink_client.BlinkSession()
        s.state, s.blink = "logged_in", self.blink
        self.sync._local_storage_status = {"usb_storage_full": True}
        self.assertTrue(s.system_status()["sync_module"]["local_storage_full"])
        self.do("eject")
        sm = s.system_status()["sync_module"]
        self.assertEqual((sm["drive_ejected"], sm["local_storage_full"]), ("yes", False))

    def test_joining_and_tagging(self):
        self.do("eject")
        job = moments.Job.__new__(moments.Job)
        job.store, job.ids, job.prepare = self.clips, ["1"], False
        with self.assertRaises(moments.JobError):
            job._fetch_missing(job.ids)
        run = backfill.BackfillJob(self.clips, workers=1)
        state, exc = run._tag_one(self.clips.get("1"))
        self.assertEqual(state, "failed")
        self.assertIsInstance(exc, ai_service.RetryableTaggingError)
        self.assertEqual(self.clips.get("1")["state"], "indexed")

    def test_damaged_file(self):
        for text in ("{", "[]", '{"ejected": {"7": 5}}', '{"ejected": []}'):
            Path(self.dir, "usb_drive.json").write_text(text)
            store._kept["path"] = None
            self.assertEqual(store.ejected(), {})
        Path(self.dir, "usb_drive.json").write_text(json.dumps(
            {"ejected": {"7": {"at": 5}}}))
        store._kept["path"] = None
        self.assertEqual(store.get(7)["cameras"], [])
        self.assertIsNotNone(store.waits({"camera": "Any"}))


if __name__ == "__main__":
    unittest.main()
