"""Phone accounts in ntfy, and the pages each person can reach."""

import asyncio
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="phones-test-"))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import register_account
from app.account import store as accounts
from app.notifications import api, ntfy, people, phones, settings_store, state


class PhoneTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        self.calls, self.fail, self.published = [], {}, []

        async def admin(method, path, body):
            self.calls.append((method, path, body))
            if (method, path) in self.fail:
                raise ntfy.NtfyError("no", self.fail[(method, path)])

        async def publish(topic, alert):
            self.published.append((topic, alert["title"]))

        for patch in (
                mock.patch.dict(os.environ, {
                    "DATA_DIR": d, "NTFY_USER": "u", "NTFY_PASSWORD": "p",
                    "NTFY_URL": "", "NTFY_BIND": "0.0.0.0", "NTFY_UPSTREAM": "",
                    "NTFY_PUBLIC_URL": "http://192.168.1.10:8091"}),
                mock.patch.object(settings_store, "DATA_DIR", d),
                mock.patch.object(settings_store, "SETTINGS_FILE", d + "/settings.json"),
                mock.patch.object(state, "DATA_DIR", d),
                mock.patch.object(state, "STATE_FILE", d + "/state.json"),
                mock.patch.object(ntfy, "admin", admin),
                mock.patch.object(ntfy, "publish", publish)):
            patch.start()
            self.addCleanup(patch.stop)
        self.app = FastAPI()
        register_account(self.app)
        self.app.include_router(api.router)
        self.ann = self.sign_in("ann", "admin")
        self.ben = self.sign_in("ben", "user")

    def sign_in(self, name, role):
        accounts.create_user(f"{name}@example.test", "password1", name.title(), role)
        client = TestClient(self.app, base_url="http://192.168.1.10:8090")
        client.post("/api/auth/login", json={"email": f"{name}@example.test",
                                             "password": "password1"})
        return client

    def test_each_person_gets_a_private_read_only_topic(self):
        a = self.ann.post("/api/notifications/me/phone").json()
        b = self.ben.post("/api/notifications/me/phone").json()
        self.assertNotEqual((a["topic"], a["username"]), (b["topic"], b["username"]))
        self.assertGreaterEqual(len(b["topic"]), 24)
        self.assertEqual(self.calls[-1], ("PUT", "/v1/users/access", {
            "username": b["username"], "topic": b["topic"],
            "permission": "read-only"}))
        again = self.ben.post("/api/notifications/me/phone").json()
        self.assertEqual(again, b)

    def test_the_password_is_only_where_it_was_asked_for(self):
        got = self.ben.post("/api/notifications/me/phone")
        shown = self.ben.get("/api/notifications/me/phone/password")
        password = shown.json()["password"]
        self.assertEqual(shown.headers["cache-control"], "no-store")
        for page in (got.text, self.ben.get("/api/notifications/me").text,
                     self.ben.get("/api/notifications/me/phone").text,
                     self.ann.get("/api/notifications/people").text):
            self.assertNotIn(password, page)
        self.assertEqual(self.ann.get("/api/notifications/me/phone/password").status_code, 404)
        new = self.ben.post("/api/notifications/me/phone/password").json()["password"]
        self.assertNotEqual(new, password)
        self.assertIn(("POST", "/v1/users", mock.ANY), self.calls)

    def test_a_failed_change_keeps_the_old_password(self):
        self.ben.post("/api/notifications/me/phone")
        url = "/api/notifications/me/phone/password"
        before = self.ben.get(url).json()
        self.fail[("POST", "/v1/users")] = 500
        self.assertEqual(self.ben.post(url).status_code, 502)
        self.assertEqual(self.ben.get(url).json(), before)

    def test_an_account_ntfy_already_has_is_brought_up_to_date(self):
        self.fail[("POST", "/v1/users")] = 409
        self.assertEqual(self.ben.post("/api/notifications/me/phone").status_code, 200)
        self.assertEqual([c[:2] for c in self.calls], [
            ("POST", "/v1/users"), ("PUT", "/v1/users"), ("PUT", "/v1/users/access")])

    def test_a_test_alert_goes_to_the_person_who_asked(self):
        url = "/api/notifications/me/test"
        self.assertEqual(self.ben.post(url).status_code, 400)
        topic = self.ben.post("/api/notifications/me/phone").json()["topic"]
        self.assertTrue(self.ben.post(url).json()["sent"])
        self.assertEqual(self.published, [(topic, "Test alert")])

    def test_choices_belong_to_the_signed_in_person(self):
        self.ben.put("/api/notifications/me", json={"about": "chosen", "subjects": ["cat"]})
        self.assertEqual(self.ann.get("/api/notifications/me").json()["settings"]["about"], "any")
        self.assertEqual(self.ben.get("/api/notifications/people").status_code, 403)
        everyone = self.ann.get("/api/notifications/people")
        self.assertNotIn("cat", everyone.text)
        self.assertEqual(len(everyone.json()["people"]), 2)
        self.assertEqual(self.ben.put("/api/notifications/settings",
                                      json={"battery_threshold_pct": 5}).status_code, 403)
        self.assertEqual(TestClient(self.app).get("/api/notifications/me").status_code, 401)

    def test_links_use_the_address_each_person_uses(self):
        self.ben.get("/api/notifications/me")
        ben = accounts.get_user_by_email("ben@example.test")["id"]
        self.assertEqual(people.get_extra(ben, "origin"), "http://192.168.1.10:8090")
        self.ben.get("http://localhost:8090/api/notifications/me")
        self.assertEqual(people.get_extra(ben, "origin"), "http://192.168.1.10:8090")

    def test_a_deleted_persons_phone_account_goes_too(self):
        name = self.ben.post("/api/notifications/me/phone").json()["username"]
        ben = accounts.get_user_by_email("ben@example.test")["id"]
        self.ann.get("/api/notifications/me")
        self.fail[("DELETE", "/v1/users")] = 0
        keep = {accounts.get_user_by_email("ann@example.test")["id"]}
        asyncio.run(phones.forget_missing(keep))
        self.assertIn(ben, people.known_ids())
        self.fail.clear()
        asyncio.run(phones.forget_missing(keep))
        self.assertIn(("DELETE", "/v1/users", {"username": name}), self.calls)
        self.assertEqual(set(people.known_ids()), keep)


if __name__ == "__main__":
    unittest.main()
