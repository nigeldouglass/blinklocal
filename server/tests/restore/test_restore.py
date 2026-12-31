"""Putting a backup back: what is allowed, and that nothing is lost."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import zipfile
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.account import auth, store as accounts
from app.backup import contents
from app.clips.picks import zip_stream
from app.clips.store import ClipStore
from app.restore import apply, checks, layout, router as rt, unpack

MP4 = b"\0\0\0\x18ftypmp42" + b"v" * 50
JPG = b"\xff\xd8\xff" + b"p" * 20
PASSWORD = "correct horse"
TOKENS = {"token": "t", "refresh_token": "r", "host": "u001.immedia-semi.com"}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name) + "/data"
        os.mkdir(self.root)
        for patch in (mock.patch.object(config, "DATA_DIR", self.root),
                      mock.patch.dict(os.environ, {"DATA_DIR": self.root}),
                      mock.patch.object(rt, "job", rt.Restore()),
                      mock.patch.object(rt, "restart"),
                      mock.patch.object(rt, "restarts_itself", lambda: False)):
            patch.start()
            self.addCleanup(patch.stop)
        auth.reset_attempts()
        self.admin = accounts.create_user("a@example.test", PASSWORD, role="admin")
        app = FastAPI()
        app.include_router(rt.router)
        self.app = app
        app.dependency_overrides[auth.require_admin] = lambda: self.admin
        self.client = TestClient(app)

    def put(self, name, data):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else json.dumps(data).encode())

    def read(self, name):
        with open(os.path.join(self.root, name), "rb") as f:
            return f.read()

    def has(self, name):
        return os.path.exists(os.path.join(self.root, name))

    def zip(self, files, top="", readme=True, how=zipfile.ZIP_STORED):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", how) as z:
            if readme:
                z.writestr(top + layout.README, "x")
            for name, data in files.items():
                z.writestr(top + name, data if isinstance(data, bytes) else json.dumps(data))
        return out.getvalue()

    def upload(self, body, status=200, kind="application/zip"):
        r = self.client.post("/api/restore/upload", content=body, headers={"Content-Type": kind})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def go(self, parts, status=200, **more):
        r = self.client.post("/api/restore", json={"parts": parts, **more})
        self.assertEqual(r.status_code, status, r.text)
        for _ in range(200):
            if rt.job.state != "unpacking":
                break
            time.sleep(.01)
        return r.json()

    def boot(self):
        apply.run(self.root)
        return json.loads(self.read("restore/last.json"))


def clip(cid, camera="Porch", **more):
    return {"id": cid, "camera": camera, "timestamp": "2026-12-30T18:05:00+00:00",
            "state": "done", "cached": True, "in_manifest": True, "duration": 5, **more}


def index(*clips):
    return {"clips": {c["id"]: c for c in clips}}


class Clips(Base):
    def test_missing_clips_come_back_and_others_are_left(self):
        self.put("clips/1.mp4", MP4 + b"mine")
        self.put("clips_index.json", index(clip("1", favourite={"by": "me"})))
        self.put("ai/metadata/1.json", {"tags": ["mine"]})
        got = self.upload(self.zip({
            "clips/1.mp4": MP4, "clips/2.mp4": MP4, "clips/2.jpg": JPG,
            "ai/metadata/1.json": {"tags": ["old"]}, "ai/metadata/2.json": {"tags": ["fox"]},
            "clips_index.json": index(clip("1"), clip("2", gone_at="x"), clip("3"))}))
        self.assertEqual(got["found"]["parts"]["videos"], {"files": 2, "bytes": 2 * len(MP4), "new": 1})
        self.assertEqual(got["found"]["cameras"], ["Porch"])
        self.go(["videos", "tags", "cache"])
        self.assertFalse(self.has("clips/2.mp4"))       # nothing moves until the restart
        last = self.boot()
        self.assertTrue(last["ok"], last)
        self.assertEqual(last["counts"]["clips_added"], 1)
        store = ClipStore(self.root + "/clips", self.root + "/clips_index.json")
        self.assertEqual({c["id"] for c in store.all_clips()}, {"1", "2"})   # 3 has no video
        two = store.get("2")
        self.assertEqual((two["cached"], two["in_manifest"], two["thumbnail_cached"]), (True, False, True))
        self.assertTrue(two["keep_copy"])
        self.assertNotIn("gone_at", two)
        self.assertEqual(store.get("1")["favourite"], {"by": "me"})
        self.assertEqual(self.read("clips/1.mp4"), MP4 + b"mine")
        self.assertEqual(json.loads(self.read("ai/metadata/1.json"))["tags"], ["mine"])
        self.assertEqual(json.loads(self.read("ai/metadata/2.json"))["tags"], ["fox"])
        self.assertFalse(self.has("restore/ready"))
        self.assertFalse(self.has("restore/upload.zip"))

    def test_tags_can_be_replaced(self):
        self.put("ai/metadata/1.json", {"tags": ["wrong"]})
        self.upload(self.zip({"ai/metadata/1.json": {"tags": ["old"]}}))
        self.go(["tags"], tags="replace")
        previous = self.boot()["previous"]
        self.assertEqual(json.loads(self.read("ai/metadata/1.json"))["tags"], ["old"])
        self.assertEqual(json.loads(self.read(f"restore/{previous}/ai/metadata/1.json"))["tags"], ["wrong"])

    def test_only_what_was_chosen(self):
        self.upload(self.zip({"clips/2.mp4": MP4, "settings.json": {"a": 1}}))
        self.go(["videos"])
        self.boot()
        self.assertFalse(self.has("settings.json"))

    def test_damaged_videos_and_pictures_are_left_out(self):
        self.upload(self.zip({"clips/2.mp4": b"<html>", "clips/3.mp4": MP4, "clips/3.jpg": b"no",
                              "clips_index.json": index(clip("2"), clip("3"))}))
        self.go(["videos", "cache"])
        last = self.boot()
        self.assertEqual((last["damaged"], last["counts"]["clips_added"]), (2, 1))
        self.assertFalse(self.has("clips/2.mp4"))

    def test_zipped_again_by_a_computer(self):
        got = self.upload(self.zip({"clips/2.mp4": MP4, "__junk": b"x"}, top="Blink_backup/",
                                   how=zipfile.ZIP_DEFLATED))
        self.assertEqual(got["found"]["parts"]["videos"]["new"], 1)
        self.go(["videos"])
        self.boot()
        self.assertEqual(self.read("clips/2.mp4"), MP4)

    def test_a_real_backup_goes_all_the_way_round(self):
        store = ClipStore(self.root + "/clips", self.root + "/clips_index.json")
        store.register_recording("1", "Porch", "2026-12-30T18:05:00+00:00", 5)
        self.put("clips/1.mp4", MP4)
        self.put("photos/11/2026-12/20261230T120000Z.jpg", JPG)
        self.put("settings.json", {"notifications": {"ntfy_password": "pw", "on": True}})
        box = contents.Contents(store, {"11": "Porch"})
        body = b"".join(zip_stream(contents.entries(box, set(contents.PARTS) - {"keys"})))
        users = self.read("accounts/users.json")
        shutil.rmtree(self.root)
        os.mkdir(self.root)
        self.put("accounts/users.json", users)
        self.upload(body)
        self.go(["videos", "photos", "settings"])
        self.assertTrue(self.boot()["ok"])
        store = ClipStore(self.root + "/clips", self.root + "/clips_index.json")
        self.assertEqual([c["id"] for c in store.all_clips()], ["1"])
        self.assertTrue(self.has("photos/11/2026-12/20261230T120000Z.jpg"))


class BadZips(Base):
    def test_names_that_reach_outside_are_left_out(self):
        got = self.upload(self.zip({
            "../evil.json": {}, "/etc/evil": b"x", "clips/../../evil.mp4": MP4,
            "clips/a/b.mp4": MP4, "main.py": b"x", "clips\\..\\x.mp4": MP4,
            "accounts/sessions.json": {}, "restore/ready/plan.json": {},
            "notifications_state.json": {}, "clips/2.mp4": MP4}))
        self.assertEqual(sum(p["files"] for p in got["found"]["parts"].values()), 1)
        self.go(["videos"])
        self.boot()
        found = [os.path.join(h, n) for h, _, ns in os.walk(os.path.dirname(self.root)) for n in ns]
        self.assertFalse([f for f in found if "evil" in f or f.endswith("x.mp4")])

    def test_not_a_backup(self):
        self.upload(b"not a zip", 400)
        self.upload(self.zip({"clips/1.mp4": MP4}, readme=False), 400)
        self.upload(self.zip({"clips/1.mp4": MP4}), 415, kind="text/plain")
        self.assertFalse(self.has("restore/upload.zip"))
        self.assertEqual(rt.job.state, "idle")

    def test_a_link_in_the_zip_is_never_made(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr(layout.README, "x")
            info = zipfile.ZipInfo("clips/9.jpg")
            info.external_attr = 0o120777 << 16
            z.writestr(info, "/etc/passwd")
        self.upload(out.getvalue())
        self.go(["cache"])
        self.boot()
        self.assertFalse(os.path.lexists(self.root + "/clips/9.jpg"))

    def test_no_room(self):
        with mock.patch.object(shutil, "disk_usage", lambda p: mock.Mock(free=1000)):
            self.upload(self.zip({"clips/1.mp4": MP4}), 507)

    def test_a_wrong_checksum(self):
        body = bytearray(self.zip({"clips/2.mp4": MP4}))
        body[body.index(b"vvvv")] = ord("w")
        self.upload(bytes(body))
        self.go(["videos"])
        self.assertEqual(self.boot()["damaged"], 1)
        self.assertFalse(self.has("clips/2.mp4"))


class Settings(Base):
    def test_current_passwords_stay_and_wrong_kinds_are_ignored(self):
        self.put("settings.json", {"n": {"ntfy_password": "now", "level": 5}, "on": True})
        self.upload(self.zip({"settings.json": {"n": {"ntfy_password": "", "level": "high"},
                                                "on": False, "extra": 1}}))
        self.go(["settings"])
        last = self.boot()
        self.assertEqual(json.loads(self.read("settings.json")),
                         {"n": {"ntfy_password": "now", "level": 5}, "on": False, "extra": 1})
        self.assertIn(b"true", self.read(f"restore/{last['previous']}/settings.json"))

    def test_damaged_settings_are_named_and_left_out(self):
        self.put("ai/settings.json", {"mine": 1})
        got = self.upload(self.zip({"ai/settings.json": b"{oops", "arming.json": [1], "settings.json": {}}))
        self.assertEqual({p[0] for p in got["found"]["problems"]}, {"AI settings", "Arming schedule"})
        self.go(["settings"])
        self.assertEqual(self.boot()["damaged"], 2)
        self.assertEqual(json.loads(self.read("ai/settings.json")), {"mine": 1})


class Keys(Base):
    def users(self, **more):
        return {"version": 1, "users": [{
            "id": "u9", "email": "b@example.test", "role": "admin", "disabled": False,
            "password": accounts.hash_password("another one"), **more}]}

    def test_need_the_password_and_sign_everyone_out(self):
        self.put("accounts/sessions.json", {"s": 1})
        self.upload(self.zip({"accounts/users.json": self.users(), "blink_tokens.json": TOKENS}))
        self.go(["keys"], 403)
        self.go(["keys"], 403, password="wrong")
        self.go(["keys"], password=PASSWORD)
        self.assertTrue(self.boot()["ok"])
        self.assertEqual(accounts.list_users()[0]["id"], "u9")
        self.assertFalse(self.has("accounts/sessions.json"))
        self.assertTrue(self.has("blink_tokens.json"))
        self.assertEqual(os.stat(self.root + "/blink_tokens.json").st_mode & 0o777, 0o600)

    def test_accounts_that_would_lock_everyone_out(self):
        for bad in (self.users(role="user"), self.users(disabled=True), self.users(password={}), {"users": 3}):
            got = self.upload(self.zip({"accounts/users.json": bad}))
            self.assertEqual(got["found"]["problems"][0][0], "Accounts")
            self.go(["keys"], password=PASSWORD)
            self.boot()
            self.assertEqual(accounts.list_users()[0]["id"], self.admin["id"])
            rt.job.forget()

    def test_a_blink_sign_in_here_is_kept(self):
        self.put("blink_tokens.json", {**TOKENS, "token": "now"})
        got = self.upload(self.zip({"blink_tokens.json": TOKENS, "ai/api_keys.env": b"K=v\n"}))
        self.assertTrue(got["found"]["keeps_blink"])
        self.go(["keys"], password=PASSWORD)
        self.boot()
        self.assertEqual(json.loads(self.read("blink_tokens.json"))["token"], "now")
        self.assertEqual(self.read("ai/api_keys.env"), b"K=v\n")

    def test_what_counts_as_wrong(self):
        for name, body in (("blink_tokens.json", {"token": "t"}),
                           ("blink_tokens.json", {**TOKENS, "host": "evil.example"}),
                           ("applehome/token.json", {"sha256": "zz"})):
            self.assertTrue(checks.problem(name, json.dumps(body).encode()), name)
        self.assertTrue(checks.problem("ai/api_keys.env", b"KEY=\n"))
        self.assertTrue(checks.problem("homeassistant/token", b""))
        self.assertIsNone(checks.problem("homeassistant/token", b"abc"))
        self.assertIsNone(checks.problem("blink_tokens.json", json.dumps(TOKENS).encode()))

    def test_a_certificate_must_match_its_key(self):
        if not shutil.which("openssl"):
            self.skipTest("needs openssl")
        files = {}
        with tempfile.TemporaryDirectory() as d:
            for n in ("ca", "server"):
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=x",
                                "-keyout", f"{d}/{n}.key", "-out", f"{d}/{n}.pem"], check=True, capture_output=True)
                for end in ("key", "pem"):
                    with open(f"{d}/{n}.{end}", "rb") as f:
                        files[f"certs/{n}.{end}"] = f.read()
        self.assertIsNone(checks.certificates(files))
        self.assertTrue(checks.certificates({**files, "certs/server.key": files["certs/ca.key"]}))
        self.assertTrue(checks.certificates({k: v for k, v in files.items() if k != "certs/ca.key"}))


class Failing(Base):
    def test_everything_goes_back_when_it_fails(self):
        self.put("settings.json", {"mine": 1})
        self.put("clips_index.json", index(clip("1")))
        self.upload(self.zip({"settings.json": {"theirs": 1}, "clips/2.mp4": MP4,
                              "clips_index.json": index(clip("2"))}))
        self.go(["settings", "videos"])
        with mock.patch.object(apply, "_merge_index", side_effect=OSError("disk full")):
            last = self.boot()
        self.assertFalse(last["ok"])
        self.assertEqual(json.loads(self.read("settings.json")), {"mine": 1})
        self.assertFalse(self.has("clips/2.mp4"))
        self.assertFalse(self.has("restore/ready"))

    def test_a_restore_that_keeps_being_cut_short_is_given_up(self):
        self.put("restore/ready/plan.json", {"clips": {}, "tags": "keep"})
        self.put("restore/ready/tries.json", {"n": 2})
        self.assertFalse(self.boot()["ok"])
        self.assertFalse(self.has("restore/ready"))

    def test_starting_never_fails(self):
        apply.run(self.root + "/nowhere")
        self.put("restore/ready/plan.json", b"\xff\xfe")
        apply.run(self.root)

    def test_leftovers_go_and_three_copies_stay(self):
        for n in range(5):
            self.put(f"restore/previous-2026010{n}-000000/x", b"x")
        self.put("restore/new/files/x", b"x")
        self.put("restore/upload.zip", b"x")
        apply.run(self.root)
        self.assertEqual(sorted(os.listdir(self.root + "/restore")),
                         [f"previous-2026010{n}-000000" for n in (2, 3, 4)])


class Access(Base):
    def test_admins_only(self):
        self.app.dependency_overrides.clear()
        with mock.patch.object(auth, "current_user", lambda request: {"id": "x", "role": "user"}):
            self.assertEqual(self.client.get("/api/restore").status_code, 403)
            self.assertEqual(self.client.delete("/api/restore").status_code, 403)
            self.upload(self.zip({}), 403)
            self.go(["settings"], 403)

    def test_one_at_a_time_and_cancel(self):
        self.go(["settings"], 409)
        rt.job.state = "unpacking"
        self.upload(self.zip({}), 409)
        self.assertEqual(self.client.delete("/api/restore").status_code, 409)
        rt.job.state = "idle"
        self.upload(self.zip({"clips/1.mp4": MP4}))
        self.assertEqual(self.client.delete("/api/restore").json()["state"], "idle")
        self.assertFalse(self.has("restore/upload.zip"))

    def test_the_restore_folder_is_never_backed_up(self):
        self.put("restore/previous-x/blink_tokens.json", b"SECRET")
        store = ClipStore(self.root + "/clips", self.root + "/clips_index.json")
        names = [f[0] for p in contents.PARTS for f in contents.Contents(store, {}).files(p)]
        self.assertFalse([n for n in names if n.startswith("restore")])


if __name__ == "__main__":
    unittest.main()
