"""What goes into a backup, and who may take one."""

import io
import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.account import auth, store as accounts
from app.backup import contents, router as _router
from app.clips import picks
from app.clips.store import ClipStore

PASSWORD = "correct horse"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        for patch in (mock.patch.object(config, "DATA_DIR", self.root),
                      mock.patch.dict(os.environ, {"DATA_DIR": self.root}),
                      mock.patch("app.blink_client.session.camera_list",
                                 lambda: [{"camera_id": "11", "name": "Porch"},
                                          {"camera_id": "22", "name": "Garden"}])):
            patch.start()
            self.addCleanup(patch.stop)
        auth.reset_attempts()
        self.store = ClipStore(self.root + "/clips", self.root + "/clips_index.json")
        for cid, camera in (("1", "Porch"), ("2", "Garden")):
            self.store.register_recording(cid, camera, "2026-12-30T18:05:00+00:00", 5)
            self.put(f"clips/{cid}.mp4", "video" + cid)
            self.put(f"clips/{cid}.jpg", "picture")
            self.put(f"clips/{cid}_share.mp4", "share")
            self.put(f"ai/metadata/{cid}.json", '{"tags": ["fox"]}')
        self.put("photos/11/2026-12/20261230T120000Z.jpg", "porch photo")
        self.put("photos/22/2026-12/20261230T120000Z.jpg", "garden photo")
        self.put("camthumbs/11.jpg", "porch")
        self.put("camthumbs/22.jpg", "garden")
        self.put("highlights/v1.mp4", "best bits")
        self.put("photos/settings.json", "{}")
        self.put("settings.json", json.dumps(
            {"notifications": {"ntfy_user": "n", "ntfy_password": "SECRET-ntfy"}}))
        for name in ("blink_tokens.json", "ai/api_keys.env", "certs/ca.key",
                     "homeassistant/token", "something_new.json"):
            self.put(name, "SECRET-" + name)
        self.put("accounts/sessions.json", "SECRET-sessions")
        self.admin = accounts.create_user("a@example.test", PASSWORD, role="admin")
        app = FastAPI()
        app.state.clip_store = self.store
        app.include_router(_router)
        self.app = app
        app.dependency_overrides[auth.require_admin] = lambda: self.admin
        self.client = TestClient(app)

    def put(self, name, text):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def ask(self, parts, status=200, **more):
        r = self.client.post("/api/backup", json={"parts": parts, **more})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def take(self, parts, **more):
        got = self.ask(parts, **more)
        r = self.client.get(got["url"])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.content), got["size"])
        self.assertEqual(r.headers["content-length"], str(got["size"]))
        z = zipfile.ZipFile(io.BytesIO(r.content))
        self.assertIsNone(z.testzip())
        self.assertEqual(len(z.namelist()), len(set(z.namelist())))
        return z


ORDINARY = [p for p in contents.PARTS if p != "keys"]


class Contents(Base):
    def test_no_secret_without_the_keys(self):
        z = self.take(ORDINARY)
        self.assertNotIn(b"SECRET", b"".join(z.read(n) for n in z.namelist()))
        self.assertIn("settings.json", z.namelist())
        self.assertIn("photos/settings.json", z.namelist())
        self.assertEqual(json.loads(z.read("settings.json"))["notifications"]["ntfy_user"], "n")

    def test_one_camera(self):
        z = self.take(["videos", "tags", "photos", "cache"], cameras=["Porch"])
        self.assertEqual(set(z.namelist()), {
            "How to restore.txt", "clips.csv", "clips_index.json", "clips/1.mp4",
            "ai/metadata/1.json", "photos/11/2026-12/20261230T120000Z.jpg",
            "clips/1.jpg", "clips/1_share.mp4", "camthumbs/11.jpg"})
        self.assertEqual(list(json.loads(z.read("clips_index.json"))["clips"]), ["1"])

    def test_only_what_was_chosen(self):
        self.assertEqual(set(self.take(["settings"]).namelist()),
                         {"How to restore.txt", "settings.json", "photos/settings.json"})

    def test_a_restored_index_is_read_back(self):
        z = self.take(["videos"])
        with tempfile.TemporaryDirectory() as new:
            z.extractall(new)
            store = ClipStore(new + "/clips", new + "/clips_index.json")
            self.assertEqual({c["id"] for c in store.all_clips()}, {"1", "2"})
            self.assertTrue(os.path.exists(store.clip_path("1")))

    def test_links_are_not_followed(self):
        os.symlink("/etc/hosts", self.root + "/highlights/x.mp4")
        self.assertNotIn("highlights/x.mp4", self.take(["highlights"]).namelist())

    def test_sizes(self):
        got = self.client.get("/api/backup").json()
        self.assertEqual(got["parts"]["videos"], {"files": 2, "bytes": 12})
        self.assertEqual([c["name"] for c in got["cameras"]], ["Garden", "Porch"])
        self.assertEqual(got["cameras"][0]["parts"]["videos"]["files"], 1)


class Keys(Base):
    def test_need_the_password(self):
        self.ask(["keys"], 403)
        self.ask(["keys"], 403, password="wrong")
        z = self.take(["keys", "settings"], password=PASSWORD)
        self.assertIn("blink_tokens.json", z.namelist())
        self.assertIn(b"SECRET-ntfy", z.read("settings.json"))
        self.assertIn("something_new.json", z.namelist())
        self.assertNotIn("accounts/sessions.json", z.namelist())
        self.assertIn(b"HOLDS PASSWORDS", z.read("How to restore.txt"))

    def test_guessing_is_stopped(self):
        for _ in range(30):
            status = self.client.post("/api/backup", json={
                "parts": ["keys"], "password": "guess"}).status_code
        self.assertEqual(status, 429)


class Access(Base):
    def test_wrong_choices(self):
        self.ask([], 422)
        self.ask(["everything"], 422)
        self.ask(["videos"], 400, cameras=[])
        self.ask(["videos"], 409, cameras=["Nowhere"])

    def test_the_address_is_only_for_who_asked(self):
        url = self.ask(["settings"])["url"]
        self.admin = {"id": "someone else", "role": "admin"}
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_admins_only(self):
        self.app.dependency_overrides.clear()
        with mock.patch.object(auth, "current_user", lambda request: {"id": "x", "role": "user"}):
            self.assertEqual(self.client.get("/api/backup").status_code, 403)
            self.ask(["settings"], 403)
            self.assertEqual(self.client.get("/api/backup/x").status_code, 403)


class LongZip(unittest.TestCase):
    def test_past_four_gigabytes(self):
        """The longer form, tried with a much lower limit so that no 4 GB
        file is needed. The marker values must then be the real ones, so
        the true offsets are checked by hand."""
        entries = [(f"{i}.txt", b"x" * 50, 50, contents.dt.datetime(2026, 12, 30)) for i in range(4)]
        with mock.patch.object(picks, "ZIP32", 150):
            data = b"".join(picks.zip_stream(entries))
            self.assertEqual(len(data), picks.zip_size(entries))
        self.assertIn(b"PK\x06\x06", data)
        self.assertIn(b"PK\x06\x07", data)

    def test_many_files_open_normally(self):
        entries = [(f"{i}", b"", 0, contents.dt.datetime(2026, 12, 30)) for i in range(66000)]
        data = b"".join(picks.zip_stream(entries))
        self.assertEqual(len(data), picks.zip_size(entries))
        self.assertEqual(len(zipfile.ZipFile(io.BytesIO(data)).namelist()), 66000)


if __name__ == "__main__":
    unittest.main()
