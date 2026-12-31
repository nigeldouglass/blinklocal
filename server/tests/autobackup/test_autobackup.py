"""Automatic backups: when, what, and what happens when it goes wrong."""

import datetime as dt
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.account import auth
from app.autobackup import mirror, places, router as rt, scheduler, store
from app.backup.contents import Contents
from app.clips.store import ClipStore
from app.restore import apply, router as restoring

MP4 = b"\0\0\0\x18ftypmp42" + b"v" * 50
JPG = b"\xff\xd8\xff" + b"p" * 20


def at(text):
    return dt.datetime.fromisoformat(text)


class When(unittest.TestCase):
    def due(self, changed, started=None, retry=None, **s):
        s = {**store.DEFAULTS, "on": True, "changed_at": changed, **s}
        return store.next_run(s, {"started": started, "retry_at": retry}).isoformat(" ", "minutes")

    def test_days(self):
        self.assertEqual(self.due("2026-12-30T10:00:00"), "2026-12-31 03:30")
        self.assertEqual(self.due("2026-12-30T01:00:00"), "2026-12-30 03:30")
        self.assertEqual(self.due("2026-12-01T10:00:00", "2026-12-30T03:30:10", every=3), "2027-01-02 03:30")
        # Made late, because the server was off: back to the usual time.
        self.assertEqual(self.due("2026-12-01T10:00:00", "2026-12-30T09:00:00"), "2026-12-31 03:30")

    def test_a_new_time_counts_from_when_it_was_chosen(self):
        self.assertEqual(self.due("2026-12-30T10:00:00", "2026-12-30T03:30:00", time="22:00"), "2026-12-30 22:00")

    def test_hours(self):
        self.assertEqual(self.due("2026-12-30T10:00:00", unit="hours", every=6), "2026-12-30 16:00")
        self.assertEqual(self.due("2026-12-30T10:00:00", "2026-12-30T16:00:20", unit="hours", every=6), "2026-12-30 22:00")

    def test_trying_again_comes_first(self):
        self.assertEqual(self.due("2026-12-01T10:00:00", "2026-12-30T03:30:00", "2026-12-30T04:00:00"), "2026-12-30 04:00")

    def test_off(self):
        self.assertIsNone(store.next_run(store.DEFAULTS, {}))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = os.path.realpath(tmp.name)
        self.root, self.out = top + "/data", top + "/backups"
        os.mkdir(self.root)
        os.mkdir(self.out)
        for patch in (mock.patch.object(config, "DATA_DIR", self.root),
                      mock.patch.dict(os.environ, {"DATA_DIR": self.root, "BACKUP_DIR": self.out}),
                      mock.patch("app.ai.store.AI_DIR", self.root + "/ai"),
                      mock.patch.object(restoring, "job", restoring.Restore()),
                      mock.patch.object(restoring, "restart"),
                      mock.patch.object(rt, "names", lambda: {"11": "Porch", "22": "Garden/Back"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.clips = ClipStore(self.root + "/clips", self.root + "/clips_index.json")
        self.add("1", "Porch")
        self.add("2", "Garden/Back")
        self.put("settings.json", '{"n": {"ntfy_password": "SECRET"}}')
        self.put("blink_tokens.json", "SECRET")
        self.alerts = []
        self.runner = scheduler.Runner(self.clips, rt.names, self.alerts.append)
        app = FastAPI()
        app.state.autobackup = self.runner
        app.include_router(rt.router)
        app.dependency_overrides[auth.require_admin] = lambda: {"id": "a", "role": "admin"}
        self.app, self.client = app, TestClient(app)

    def add(self, cid, camera):
        self.clips.register_recording(cid, camera, "2026-12-30T18:05:00+00:00", 5)
        self.put(f"clips/{cid}.mp4", MP4)
        self.put(f"clips/{cid}.jpg", JPG)
        self.put(f"ai/metadata/{cid}.json", json.dumps(
            {"tags": ["fox"], "summary": "=A fox", "tag_origins": {"fox": "ai"}}))

    def put(self, name, data):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())

    def place(self, status=200, **more):
        r = self.client.put("/api/backups/place", json={"kind": "folder", **more})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def run_it(self, by_hand=True):
        self.runner.run(by_hand)
        return store.state()["result"]

    def files(self):
        return sorted(os.path.relpath(os.path.join(h, n), self.out)
                      for h, _, ns in os.walk(self.out) for n in ns)


class Copying(Base):
    def test_folders_names_and_no_secrets(self):
        self.place()
        got = self.run_it()
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["counts"], {"tags": 2, "thumbnails": 2, "videos": 2})
        files = self.files()
        self.assertIn("videos/Garden-Back/2026-12-30 18-05-00 2.mp4", files)
        self.assertIn("thumbnails/Porch/2026-12-30 18-05-00 1.jpg", files)
        self.assertIn("tags/Porch/2026-12-30 18-05-00 1.json", files)
        body = b"".join(Path(self.out, f).read_bytes() for f in files)
        self.assertNotIn(b"SECRET", body)
        sheet = Path(self.out, "clips.csv").read_text("utf-8-sig")
        self.assertIn("fox,'=A fox", sheet)
        self.assertFalse([f for f in files if f.endswith(".part")])

    def test_only_what_is_new_is_copied(self):
        self.place()
        self.run_it()
        self.assertEqual(self.run_it()["counts"], {})
        self.add("3", "Porch")
        self.put("ai/metadata/1.json", '{"tags": ["cat"]}')
        self.assertEqual(self.run_it()["counts"], {"tags": 2, "thumbnails": 1, "videos": 1})

    def test_deleted_and_renamed_clips_stay(self):
        self.place()
        self.run_it()
        self.clips.remove("1", lambda rec: None)
        os.remove(self.root + "/ai/metadata/1.json")
        self.clips.mark(["2"], "camera", "Lawn")
        self.assertEqual(self.run_it()["counts"], {})
        self.assertIn("videos/Porch/2026-12-30 18-05-00 1.mp4", self.files())
        self.assertIn("1", json.loads(Path(self.out, "clips_index.json").read_text())["clips"])
        self.assertIn("Porch", Path(self.out, "clips.csv").read_text("utf-8-sig"))

    def test_other_folder_names_and_one_camera(self):
        self.place()
        r = self.client.put("/api/backups", json={"cameras": ["Porch"], "parts": ["videos", "tags"],
                            "folders": {"videos": "Cached videos", "thumbnails": "Pictures", "tags": "Notes"}})
        self.assertEqual(r.status_code, 200, r.text)
        self.run_it()
        self.assertEqual([f for f in self.files() if "/" in f],
                         ["Cached videos/Porch/2026-12-30 18-05-00 1.mp4", "Notes/Porch/2026-12-30 18-05-00 1.json"])

    def test_settings_are_kept_when_they_change(self):
        self.place()
        with mock.patch.object(mirror, "KEEP_SETTINGS", 2):
            for n in range(4):
                self.put("arming.json", json.dumps({"n": n}))
                with mock.patch.object(mirror.dt, "datetime", wraps=dt.datetime) as clock:
                    clock.now.return_value = dt.datetime(2026, 12, 30, n)
                    self.run_it()
                    self.run_it()
        self.assertEqual(len(os.listdir(self.out + "/settings")), 2)

    def test_there_and_back(self):
        self.place()
        self.run_it()
        for cid in "12":
            for end in (f"clips/{cid}.mp4", f"clips/{cid}.jpg", f"ai/metadata/{cid}.json"):
                os.remove(os.path.join(self.root, end))
        os.remove(self.root + "/clips_index.json")
        r = self.client.post("/api/backups/restore")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["found"]["cameras"], ["Garden/Back", "Porch"])
        job = restoring.job
        job.work({"videos", "tags", "cache", "settings"}, "keep")
        self.assertIsNone(job.problem)
        apply.run(self.root)
        self.assertEqual({c["id"] for c in ClipStore(self.root + "/clips", self.root + "/clips_index.json").all_clips()}, {"1", "2"})
        self.assertEqual(Path(self.root, "clips/2.mp4").read_bytes(), MP4)
        self.assertEqual(json.loads(Path(self.root, "settings.json").read_text())["n"]["ntfy_password"], "SECRET")


class Trouble(Base):
    def test_a_drive_that_went_away_is_never_started_again(self):
        self.place()
        self.run_it()
        shutil.rmtree(self.out)
        self.assertIn("connected", self.run_it()["problem"])
        os.mkdir(self.out)          # what Docker makes in its place
        self.assertIn("empty", self.run_it()["problem"])
        self.assertEqual(self.files(), [])

    def test_two_more_tries_then_one_alert(self):
        self.place()
        self.client.put("/api/backups", json={"on": True})
        shutil.rmtree(self.out)
        for n in range(3):
            self.run_it(by_hand=False)
            self.assertEqual(bool(store.state()["retry_at"]), n < 2)
        self.assertEqual([a["title"] for a in self.alerts], ["The automatic backup failed"])
        for _ in range(3):
            self.run_it(by_hand=False)
        self.assertEqual(len(self.alerts), 1)
        os.mkdir(self.out)
        self.place()
        self.run_it(by_hand=False)
        self.assertEqual(self.alerts[-1]["title"], "Backups are working again")

    def test_no_room(self):
        self.place()
        with mock.patch.object(places.Folder, "_free", lambda self: 1000):
            self.assertIn("space", self.run_it()["problem"])
        self.assertFalse(os.path.exists(self.out + "/videos"))

    def test_a_clip_deleted_on_the_way_is_left_out(self):
        self.place()
        real = Contents.files

        def files(box, part):
            out = real(box, part)
            if part == "videos":
                os.remove(self.root + "/clips/1.mp4")
            return out
        with mock.patch.object(Contents, "files", files):
            got = self.run_it()
        self.assertTrue(got["ok"])
        self.assertEqual(got["counts"]["videos"], 1)

    def test_stop(self):
        self.place()
        with mock.patch.object(scheduler.Runner, "say", lambda s, t: s._stop.set()):
            self.assertIn("stopped", self.run_it()["problem"])
        self.assertTrue(self.run_it()["ok"])

    def test_a_link_in_the_backup_is_not_followed(self):
        self.place()
        os.symlink(self.root, self.out + "/videos")
        self.assertFalse(self.run_it()["ok"])
        self.assertFalse(os.path.exists(self.root + "/Porch"))


class Choices(Base):
    def put_settings(self, status=200, **s):
        r = self.client.put("/api/backups", json=s)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_what_is_refused(self):
        self.put_settings(400, on=True)         # nowhere to go yet
        self.place()
        self.put_settings(400, unit="hours", every=24)
        self.put_settings(400, every=0)
        self.put_settings(400, time="25:00")
        self.put_settings(400, on=True, parts=[])
        self.put_settings(400, on=True, cameras=[])
        self.put_settings(422, parts=["keys"])
        for bad in ("../x", "photos", "a/b", "", "tags"):
            self.put_settings(400, folders={"videos": bad, "thumbnails": "t", "tags": "tags"})
        got = self.put_settings(on=True, unit="hours", every=6)
        self.assertTrue(got["next"])

    def test_the_address_must_be_at_home(self):
        for server in ("8.8.8.8", "", "a b", "no-such-name.invalid"):
            self.place(400, kind="share", server=server, share="x")
        self.place(400, kind="share", server="127.0.0.1", share="a\\b")
        self.place(400, kind="share", server="127.0.0.1", share="x", folder="../y")

    def test_a_saved_password_goes_only_to_its_own_server(self):
        store.set_password("SECRET")
        store.update({"place": {"kind": "share", "server": "127.0.0.1", "share": "x", "folder": "",
                                "username": "me", "id": "i"}})
        seen = []

        def share(server, *a, **k):
            seen.append((server, a[3]))
            raise places.PlaceError("no")
        with mock.patch.object(places, "Share", share):
            self.place(400, kind="share", server="127.0.0.1", share="y", username="me")
            self.place(400, kind="share", server="127.0.0.9", share="x", username="me")
        self.assertEqual(seen, [("127.0.0.1", "SECRET")])
        self.assertNotIn("SECRET", self.client.get("/api/backups").text)
        self.assertEqual(os.stat(self.root + "/autobackup/password").st_mode & 0o777, 0o600)

    def test_admins_only(self):
        self.app.dependency_overrides.clear()
        with mock.patch.object(auth, "current_user", lambda request: {"id": "x", "role": "user"}):
            for method, path in (("get", ""), ("put", ""), ("put", "/place"), ("post", "/run"),
                                 ("post", "/stop"), ("post", "/restore")):
                r = getattr(self.client, method)("/api/backups" + path)
                self.assertEqual(r.status_code, 403, path)


@unittest.skipUnless(os.environ.get("TEST_SMB_PORT"), "needs a test file server")
class RealShare(Base):
    """Against a real Samba server: TEST_SMB_PORT, user tester/secret1,
    shares `private` and `guest`."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"BACKUP_SMB_PORT": os.environ["TEST_SMB_PORT"]})
        patch.start()
        self.addCleanup(patch.stop)

    def share(self, status=200, **more):
        return self.place(status, **{"kind": "share", "server": "127.0.0.1", "share": "private",
                                     "folder": "Cameras/" + os.path.basename(os.path.dirname(self.root)),
                                     "username": "tester", "password": "secret1", **more})

    def test_there_and_back(self):
        self.share()
        got = self.run_it()
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["counts"], {"tags": 2, "thumbnails": 2, "videos": 2})
        self.assertEqual(self.run_it()["counts"], {})
        self.put("ai/metadata/1.json", '{"tags": ["cat"]}')
        self.assertEqual(self.run_it()["counts"], {"tags": 1})
        os.remove(self.root + "/clips/1.mp4")
        r = self.client.post("/api/backups/restore")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["found"]["parts"]["videos"]["new"], 1)
        restoring.job.work({"videos"}, "keep")
        apply.run(self.root)
        self.assertEqual(Path(self.root, "clips/1.mp4").read_bytes(), MP4)

    def test_as_a_guest(self):
        self.share(share="guest", username="", password="")
        got = self.run_it()
        self.assertTrue(got["ok"], got)

    def test_what_a_person_is_told(self):
        self.assertIn("password", self.share(400, password="wrong")["detail"])
        self.assertIn("no shared folder", self.share(400, share="nothing")["detail"])
        self.assertIn("allowed", self.share(400, share="readonly")["detail"])
        with mock.patch.dict(os.environ, {"BACKUP_SMB_PORT": "9"}):
            self.assertIn("didn't answer", self.share(400)["detail"])


if __name__ == "__main__":
    unittest.main()
