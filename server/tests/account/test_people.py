"""Looking after accounts: who may, the last admin, ending sessions, and
what goes when an account is removed. Invented people only."""

import os
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="people-test-"))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import auth, register_account, sessions, settings_store, store
from app.homeassistant import store as homeassistant
from app.notifications import api, ntfy, people, settings_store as alert_settings, state

SECRET = "invented-pass-1"
NEW = "invented-pass-2"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = d = tmp.name
        self.calls, self.ntfy_down = [], False

        async def admin(method, path, body):
            self.calls.append((method, path, body))
            if self.ntfy_down:
                raise ntfy.NtfyError("no answer")

        for patch in (
                mock.patch.dict(os.environ, {"DATA_DIR": d, "NTFY_USER": "u", "NTFY_PASSWORD": "p"}),
                mock.patch.object(alert_settings, "DATA_DIR", d),
                mock.patch.object(alert_settings, "SETTINGS_FILE", d + "/settings.json"),
                mock.patch.object(state, "DATA_DIR", d),
                mock.patch.object(state, "STATE_FILE", d + "/state.json"),
                mock.patch.object(ntfy, "admin", admin)):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("ADMIN_EMAIL", None)
        os.environ.pop("ADMIN_PASSWORD", None)
        settings_store._cache.update({"mtime": None, "settings": None})
        auth.reset_attempts()
        self.app = FastAPI()
        register_account(self.app)
        self.app.include_router(api.router)
        self.ann, self.ann_id = self.person("ann", "admin")
        self.ben, self.ben_id = self.person("ben", "user")

    def person(self, name, role):
        uid = store.create_user(f"{name}@example.test", SECRET, name.title(), role)["id"]
        return self.sign_in(name), uid

    def sign_in(self, name, password=SECRET, expect=200):
        client = TestClient(self.app)
        got = client.post("/api/auth/login", json={"email": f"{name}@example.test",
                                                   "password": password})
        self.assertEqual(got.status_code, expect, got.text)
        return client

    def signed_in(self, client):
        return client.get("/api/auth/me").json()["authenticated"]

    def patch(self, uid, by=None, **changes):
        return (by or self.ann).patch(f"/api/auth/users/{uid}", json=changes)


class PermissionTests(Base):
    def test_only_an_admin_manages_accounts(self):
        nobody = TestClient(self.app)
        for enforce in (True, False):       # turning sign-in off opens none of it
            settings_store.update_settings({"enforce_auth": enforce})
            for who, code in ((self.ben, 403), (nobody, 401)):
                for method, path, body in (
                        ("GET", "", None),
                        ("POST", "", {"email": "x@example.test", "password": SECRET, "role": "admin"}),
                        ("PATCH", "/" + self.ben_id, {"role": "admin"}),
                        ("PATCH", "/" + self.ben_id, {"name": "Me"}),
                        ("DELETE", "/" + self.ann_id, None)):
                    got = who.request(method, "/api/auth/users" + path, json=body)
                    self.assertEqual(got.status_code, code, (method, path, enforce))
            self.assertEqual(nobody.post("/api/auth/password", json={
                "current_password": SECRET, "new_password": NEW}).status_code, 401)
        self.assertEqual(len(store.list_users()), 2)

    def test_no_answer_repeats_a_password(self):
        with self.assertLogs(level="INFO") as logs:
            import logging
            logging.getLogger().info("start")
            replies = [
                self.ann.post("/api/auth/users", json={"email": "cat@example.test", "password": NEW}),
                self.ann.post("/api/auth/users", json={"password": NEW}),
                self.ann.post("/api/auth/users", json={"email": "bad", "password": NEW}),
                self.ann.post("/api/auth/users", json={"email": "d@example.test", "password": 12345678}),
                self.ann.post("/api/auth/users", json={"email": "d@example.test", "password": "sh0rt!"}),
                self.patch(self.ben_id, password="sh0rt!"),
                self.patch(self.ben_id, password=NEW),
                self.ann.post("/api/auth/password", json={"current_password": SECRET, "new_password": "sh0rt!"}),
                self.ann.post("/api/auth/password", json={"current_password": SECRET}),
                self.ann.get("/api/auth/users"), self.ann.get("/api/auth/me")]
        self.assertEqual([r.status_code for r in replies],
                         [201, 400, 400, 400, 400, 400, 200, 400, 400, 200, 200])
        text = "\n".join([r.text for r in replies] + logs.output)
        for hidden in (NEW, SECRET, "sh0rt!", "12345678", "salt", "pbkdf2", '"hash"'):
            self.assertNotIn(hidden, text)

    def test_names_are_tidied_and_limited(self):
        self.assertEqual(self.patch(self.ben_id, name="  Ben \n Lee ").json()["user"]["name"], "Ben Lee")
        self.assertEqual(self.patch(self.ben_id, name="x" * 61).status_code, 400)


class LastAdminTests(Base):
    def test_the_last_admin_stays_whatever_is_tried(self):
        for change in ({"role": "user"}, {"disabled": True}, {"role": "user", "name": "A"}):
            got = self.patch(self.ann_id, **change)
            self.assertEqual(got.status_code, 400)
            self.assertIn("last active admin", got.json()["detail"])
        self.assertEqual(self.ann.delete(f"/api/auth/users/{self.ann_id}").status_code, 400)
        self.assertEqual(store.get_user(self.ann_id)["name"], "Ann")
        self.assertTrue(self.signed_in(self.ann))

    def test_an_admin_who_is_switched_off_does_not_count(self):
        _cat, cat_id = self.person("cat", "admin")
        self.assertEqual(self.patch(cat_id, disabled=True).status_code, 200)
        self.assertEqual(self.patch(self.ann_id, role="user").status_code, 400)

    def test_two_admins_cannot_remove_each_other_at_once(self):
        """The http and https servers run in two threads."""
        for _ in range(5):
            for u in store.list_users():
                if u["id"] != self.ben_id:
                    store._write([x for x in store.list_users() if x["id"] == self.ben_id])
            a = store.create_user("a@example.test", SECRET, "A", "admin")["id"]
            b = store.create_user("b@example.test", SECRET, "B", "admin")["id"]
            gate, refused = threading.Barrier(2), []

            def go(work):
                gate.wait()
                try:
                    work()
                except store.LastAdmin:
                    refused.append(1)

            threads = [threading.Thread(target=go, args=(w,)) for w in (
                lambda: store.delete_user(a), lambda: store.update_user(b, {"role": "user"}))]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(len(refused), 1)
            self.assertIsNotNone(store.last_active_admin_id())

    def test_acting_on_your_own_account(self):
        _cat, cat_id = self.person("cat", "admin")
        self.assertEqual(self.ann.delete(f"/api/auth/users/{self.ann_id}").status_code, 400)
        self.assertEqual(self.patch(self.ann_id, disabled=True).status_code, 400)
        # Their own password needs the current one.
        self.assertEqual(self.patch(self.ann_id, password=NEW).status_code, 400)
        self.sign_in("ann")
        self.assertEqual(self.patch(self.ann_id, name="Annie").status_code, 200)
        self.assertTrue(self.signed_in(self.ann))
        # Giving up the role is allowed while someone else has it.
        self.assertEqual(self.patch(self.ann_id, role="user").status_code, 200)
        self.assertFalse(self.signed_in(self.ann))
        self.assertEqual(self.sign_in("ann").get("/api/auth/users").status_code, 403)
        self.assertEqual(store.last_active_admin_id(), cat_id)


class SessionTests(Base):
    def test_a_new_role_password_or_switch_off_ends_every_session(self):
        for change, password in (({"role": "admin"}, SECRET), ({"password": NEW}, NEW),
                                 ({"disabled": True}, None)):
            store.update_user(self.ben_id, {"role": "user", "password": SECRET, "disabled": False})
            phone, laptop = self.sign_in("ben"), self.sign_in("ben")
            self.assertEqual(self.patch(self.ben_id, **change).status_code, 200)
            for device in (phone, laptop):
                self.assertFalse(self.signed_in(device), change)
                self.assertEqual(device.get("/api/notifications/me").status_code, 401)
            self.assertTrue(self.signed_in(self.ann))
            if password:
                self.sign_in("ben", password)

    def test_other_changes_do_not(self):
        self.assertEqual(self.patch(self.ben_id, name="Benny", role="user").status_code, 200)
        self.assertTrue(self.signed_in(self.ben))

    def test_changing_your_own_password(self):
        other = self.sign_in("ben")
        def change(now, new):
            return self.ben.post("/api/auth/password", json={"current_password": now, "new_password": new})
        self.assertEqual(change("not it", NEW).status_code, 403)
        self.assertTrue(self.signed_in(other))
        self.assertEqual(change(SECRET, NEW).status_code, 200)
        self.assertEqual((self.signed_in(self.ben), self.signed_in(other)), (True, False))
        self.sign_in("ben", SECRET, 401)
        self.sign_in("ben", NEW)
        self.assertTrue(self.signed_in(self.ann))

    def test_the_current_password_cannot_be_guessed_for_ever(self):
        settings_store.update_settings({"login_max_attempts": 3})
        codes = [self.ben.post("/api/auth/password", json={
            "current_password": f"guess {n}", "new_password": NEW}).status_code for n in range(5)]
        self.assertEqual(codes, [403, 403, 403, 429, 429])
        self.sign_in("ben")     # signing in, and everyone else, is not affected

    def test_a_sign_in_under_way_does_not_outlive_a_change(self):
        real = sessions.create_session

        def slow(uid, days):
            store.update_user(self.ben_id, {"password": NEW})
            sessions.destroy_user_sessions(self.ben_id)
            return real(uid, days)

        with mock.patch.object(sessions, "create_session", slow):
            self.sign_in("ben", SECRET, 401)
        self.assertEqual(sessions.destroy_user_sessions(self.ben_id), 0)


class RemovalTests(Base):
    def setUp(self):
        super().setUp()
        for who, uid in ((self.ann, self.ann_id), (self.ben, self.ben_id)):
            who.post("/api/notifications/me/phone")
            who.put("/api/notifications/me", json={"low_battery": False})
            who.put("/api/auth/preferences", json={"moments": False})
            homeassistant.set_services(uid, ["notify.phone_" + uid[:4]])
        st = state.load()
        event = state.add_event(st, "Porch", "motion", "Seen")
        for uid in (self.ann_id, self.ben_id):
            event["people"][uid] = {"status": "sent"}
            st["last_sent"][uid] = {"Porch": {"time": "x", "rank": 1}}
            st["failures"][uid] = {"ntfy": {"time": "x", "detail": "y"}}
            st["groups"][uid] = {"id": "g"}
            st["absence_told"][uid] = {"hedgehog": "2026-12-20"}
        state.save(st)
        self.ntfy_name = people.get_extra(self.ben_id, "phone")["username"]
        self.calls.clear()

    def left(self, uid):
        found = []
        for folder, _dirs, names in os.walk(self.dir):
            for name in names:
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    if uid in fh.read():
                        found.append(name)
        return sorted(found)

    def test_nothing_of_theirs_is_left(self):
        self.assertIn("people.json", self.left(self.ben_id))
        self.assertEqual(self.ann.delete(f"/api/auth/users/{self.ben_id}").status_code, 200)
        self.assertFalse(self.signed_in(self.ben))
        self.sign_in("ben", expect=401)
        self.assertEqual(self.left(self.ben_id), [])
        self.assertEqual(self.calls, [("DELETE", "/v1/users", {"username": self.ntfy_name})])
        # And everyone else's is as it was.
        self.assertTrue(self.signed_in(self.ann))
        self.assertIsNotNone(people.get_extra(self.ann_id, "phone"))
        self.assertFalse(people.get_settings(self.ann_id)["low_battery"])
        self.assertEqual(len(homeassistant.services_for(self.ann_id)), 1)
        self.assertIn(self.ann_id, state.load()["failures"])
        for kept in ("groups", "absence_told"):
            self.assertEqual(list(state.load()[kept]), [self.ann_id])
        self.assertFalse(store.public_user(store.get_user(self.ann_id))["preferences"]["moments"])

    def test_ntfy_out_of_reach(self):
        """The account goes at once; its ntfy sign-in is kept until ntfy
        has deleted it, which the delivery loop goes on trying."""
        self.ntfy_down = True
        with self.assertLogs("notifications.phones", "WARNING"):
            self.assertEqual(self.ann.delete(f"/api/auth/users/{self.ben_id}").status_code, 200)
        self.assertFalse(self.signed_in(self.ben))
        self.assertEqual(self.left(self.ben_id), ["people.json"])


if __name__ == "__main__":
    unittest.main()
