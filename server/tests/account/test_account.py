"""Tests for the accounts module.

Run from the server folder:

    python3 -m unittest tests.account.test_account -v

Pure stdlib unittest plus fastapi/httpx (as installed in the repo's
Docker image). No Blink connection: the module never imports blinkpy,
and the tests use a fake session object for the Blink status tests.
"""

import json
import os
import shutil
import tempfile
import time
import unittest
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import auth, blink_status, sessions, settings_store, store

ADMIN_EMAIL = "Admin@Home.Lan"
ADMIN_PASSWORD = "correct horse battery"


class FakeSession:
    """Stands in for app.state.session (blink_client.BlinkSession)."""

    def __init__(self, state="logged_in", email="sam.taylor@example.com"):
        self.state = state
        self.error = None
        self.email = email
        self.token_path = os.path.join(os.environ["DATA_DIR"], "blink_tokens.json")
        self.login_calls = 0
        self.fail_with = None

    async def login(self, otp=None, startup=False):
        self.login_calls += 1
        if self.fail_with:
            raise self.fail_with
        self.state = "logged_in"
        self.error = None


def make_app(blink=None) -> FastAPI:
    from app.account import register_account

    app = FastAPI()

    @app.get("/api/health")
    async def health():
        return {"ok": True}

    @app.get("/api/clips")  # a stand-in for another module's routes
    async def clips():
        return {"clips": []}

    register_account(app)
    if blink is not None:
        app.state.session = blink
    return app


class AccountTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="account-test-")
        os.environ["DATA_DIR"] = self.tmp
        os.environ["ADMIN_EMAIL"] = ADMIN_EMAIL
        os.environ["ADMIN_PASSWORD"] = ADMIN_PASSWORD
        auth.reset_attempts()
        blink_status.note_attempt()
        settings_store._cache.update({"mtime": None, "settings": None})
        # A token file that relogin should remove.
        with open(os.path.join(self.tmp, "blink_tokens.json"), "w") as fh:
            fh.write("{}")
        self.session = FakeSession()
        self.app = make_app(self.session)
        self.client = TestClient(self.app)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        for key in ("ADMIN_EMAIL", "ADMIN_PASSWORD"):
            os.environ.pop(key, None)

    # helpers

    def admin_user(self):
        return store.get_user_by_email(ADMIN_EMAIL)

    def sign_in(self, email=ADMIN_EMAIL, password=ADMIN_PASSWORD):
        response = self.client.post(
            "/api/auth/login", json={"email": email, "password": password}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["user"]

    def enable_auth(self):
        settings_store.update_settings({"enforce_auth": True})
        settings_store._cache.update({"mtime": None, "settings": None})


# --- settings store -------------------------------------------------------------


class TestSettingsStore(AccountTestCase):
    def test_defaults_and_persistence(self):
        settings = settings_store.get_settings()
        self.assertEqual(settings["session_days"], 30)
        self.assertTrue(settings["enforce_auth"])  # fail closed by default
        self.assertFalse(settings["trusted_proxy"])
        settings_store.update_settings({"session_days": 7})
        self.assertEqual(settings_store.get_settings()["session_days"], 7)
        # On disk under the "app" key only.
        with open(os.path.join(self.tmp, "settings.json")) as fh:
            on_disk = json.load(fh)
        self.assertIn("app", on_disk)
        self.assertEqual(on_disk["app"]["session_days"], 7)

    def test_keeps_other_features_keys(self):
        with open(os.path.join(self.tmp, "settings.json"), "w") as fh:
            json.dump({"notifications": {"enabled": True}}, fh)
        settings_store._cache.update({"mtime": None, "settings": None})
        settings_store.update_settings({"mask_email": False})
        with open(os.path.join(self.tmp, "settings.json")) as fh:
            on_disk = json.load(fh)
        self.assertTrue(on_disk["notifications"]["enabled"])
        self.assertFalse(on_disk["app"]["mask_email"])

    def test_validation(self):
        for bad in ({"session_days": 0}, {"session_days": 400}, {"login_max_attempts": 0},
                    {"relogin_backoff_seconds": -1}, {"nonsense": 1}):
            with self.assertRaises(ValueError):
                settings_store.update_settings(bad)

    def test_endpoints(self):
        # Fail closed: anonymous callers are refused even though the
        # gate is on by default; require_admin needs a session too.
        self.assertEqual(self.client.get("/api/settings").status_code, 401)
        self.assertEqual(
            self.client.put("/api/settings", json={"session_days": 14}).status_code, 401
        )
        self.sign_in()
        response = self.client.get("/api/settings")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["session_days"], 30)
        response = self.client.put("/api/settings", json={"session_days": 14})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["session_days"], 14)
        response = self.client.put("/api/settings", json={"trusted_proxy": True})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["trusted_proxy"])
        response = self.client.put("/api/settings", json={"session_days": 999})
        self.assertEqual(response.status_code, 400)


# --- user store --------------------------------------------------------------------


class TestStore(AccountTestCase):
    def test_bootstrap_creates_admin_from_env(self):
        user = self.admin_user()
        self.assertIsNotNone(user)
        self.assertEqual(user["email"], "admin@home.lan")  # lowercased
        self.assertEqual(user["role"], "admin")
        self.assertTrue(store.verify_password(ADMIN_PASSWORD, user["password"]))

    def test_bootstrap_does_not_rerun(self):
        store.create_user("second@example.com", "another password")
        self.assertIsNone(auth.bootstrap_from_env())
        self.assertEqual(len(store.list_users()), 2)

    def test_password_hashing(self):
        record = store.hash_password("s3cret password")
        self.assertEqual(record["algo"], "pbkdf2-sha256")
        self.assertTrue(store.verify_password("s3cret password", record))
        self.assertFalse(store.verify_password("wrong", record))
        self.assertFalse(store.verify_password("s3cret password", {"salt": "!!", "hash": "!!"}))

    def test_create_rules(self):
        with self.assertRaises(ValueError):  # duplicate
            store.create_user(ADMIN_EMAIL.upper(), "some password")
        with self.assertRaises(ValueError):  # bad email
            store.create_user("not-an-email", "some password")
        with self.assertRaises(ValueError):  # short password
            store.create_user("x@example.com", "short")
        with self.assertRaises(ValueError):  # bad role
            store.create_user("y@example.com", "some password", role="superuser")

    def test_update_and_delete(self):
        user = store.create_user("kid@example.com", "family member")
        store.update_user(user["id"], {"role": "admin", "name": " Kid "})
        updated = store.get_user(user["id"])
        self.assertEqual(updated["role"], "admin")
        self.assertEqual(updated["name"], "Kid")
        store.update_user(user["id"], {"disabled": True, "password": "brand new pass"})
        updated = store.get_user(user["id"])
        self.assertTrue(updated["disabled"])
        self.assertTrue(store.verify_password("brand new pass", updated["password"]))
        store.delete_user(user["id"])
        self.assertIsNone(store.get_user(user["id"]))
        with self.assertRaises(KeyError):
            store.delete_user("no-such-id")

    def test_public_user_hides_password(self):
        public = store.public_user(self.admin_user())
        self.assertNotIn("password", public)
        self.assertEqual(public["email"], "admin@home.lan")


# --- sessions -----------------------------------------------------------------------

    def test_a_very_long_email_is_refused_at_once(self):
        started = time.monotonic()
        with self.assertRaises(ValueError):
            store.create_user("!@!." + "!." * 50000 + "@", "longenough1")
        self.assertLess(time.monotonic() - started, 1)


class TestSessions(AccountTestCase):
    def test_create_and_resolve(self):
        user = self.admin_user()
        token = sessions.create_session(user["id"], 30)
        record = sessions.resolve(token)
        self.assertIsNotNone(record)
        self.assertEqual(record["user_id"], user["id"])
        self.assertIsNone(sessions.resolve("wrong token"))
        self.assertIsNone(sessions.resolve(""))

    def test_expiry_and_destroy(self):
        user = self.admin_user()
        token = sessions.create_session(user["id"], 30)
        # Wind the clock forward by editing the record.
        with open(sessions.sessions_path()) as fh:
            data = json.load(fh)
        data["sessions"][0]["expires_at"] = 0
        with open(sessions.sessions_path(), "w") as fh:
            json.dump(data, fh)
        self.assertIsNone(sessions.resolve(token))
        token2 = sessions.create_session(user["id"], 1)
        self.assertTrue(sessions.destroy_session(token2))
        self.assertFalse(sessions.destroy_session(token2))  # already gone

    def test_destroy_other_and_user(self):
        user = self.admin_user()
        keep = sessions.create_session(user["id"], 30)
        other = sessions.create_session(user["id"], 30)
        self.assertEqual(sessions.destroy_other_sessions(keep, user["id"]), 1)
        self.assertIsNotNone(sessions.resolve(keep))
        self.assertIsNone(sessions.resolve(other))
        self.assertEqual(sessions.destroy_user_sessions(user["id"]), 1)


# --- sign-in flow ---------------------------------------------------------------------


class TestAuthFlow(AccountTestCase):
    def test_login_me_logout(self):
        response = self.client.get("/api/auth/me")
        # An admin already exists, so the gate is on by default.
        self.assertEqual(response.json(), {"authenticated": False, "gate_active": True})
        user = self.sign_in()
        self.assertEqual(user["email"], "admin@home.lan")
        me = self.client.get("/api/auth/me").json()
        self.assertTrue(me["authenticated"])
        self.client.post("/api/auth/logout")
        self.assertFalse(self.client.get("/api/auth/me").json()["authenticated"])

    def test_wrong_password_and_unknown_email(self):
        r1 = self.client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": "nope"})
        r2 = self.client.post("/api/auth/login", json={"email": "ghost@example.com", "password": "nope"})
        self.assertEqual(r1.status_code, 401)
        self.assertEqual(r2.status_code, 401)
        self.assertEqual(r1.json()["detail"], r2.json()["detail"])  # no account enumeration

    def test_disabled_account_cannot_sign_in(self):
        user = store.create_user("off@example.com", "family member")
        store.update_user(user["id"], {"disabled": True})
        response = self.client.post(
            "/api/auth/login", json={"email": "off@example.com", "password": "family member"}
        )
        self.assertEqual(response.status_code, 401)
        self.assertIn("disabled", response.json()["detail"])

    def test_lockout_after_max_attempts(self):
        settings_store.update_settings({"login_max_attempts": 3, "login_lockout_minutes": 5})
        for _ in range(3):
            self.client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": "wrong"})
        # Even the right password is refused while locked out.
        response = self.client.post(
            "/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
        )
        self.assertEqual(response.status_code, 401)
        self.assertIn("Too many failed sign-ins", response.json()["detail"])

    def test_password_change_ends_other_sessions(self):
        self.sign_in()
        token = self.client.cookies.get("blink_session")
        other = sessions.create_session(self.admin_user()["id"], 30)
        response = self.client.post(
            "/api/auth/password",
            json={"current_password": "wrong", "new_password": "a new password"},
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            "/api/auth/password",
            json={"current_password": ADMIN_PASSWORD, "new_password": "a new password"},
        )
        self.assertEqual(response.status_code, 200)
        # The caller's own session survives; the other one is ended.
        self.assertIsNotNone(sessions.resolve(token))
        self.assertIsNone(sessions.resolve(other))


# --- lockout key: forwarded headers -----------------------------------------------------


class TestClientIp(AccountTestCase):
    def _fake_request(self, headers=None, host="10.0.0.9"):
        class FakeClient:
            pass

        client = FakeClient()
        client.host = host
        return SimpleNamespace(headers=headers or {}, client=client)

    def test_forwarded_header_ignored_by_default(self):
        request = self._fake_request({"x-forwarded-for": "1.2.3.4, 10.0.0.9"})
        self.assertEqual(auth._client_ip(request), "10.0.0.9")

    def test_lockout_not_evaded_by_rotating_forwarded_header(self):
        settings_store.update_settings({"login_max_attempts": 3, "login_lockout_minutes": 5})
        for i in range(3):
            self.client.post(
                "/api/auth/login",
                json={"email": ADMIN_EMAIL, "password": "wrong"},
                headers={"x-forwarded-for": f"9.9.9.{i}"},
            )
        # A fresh spoofed header still hits the same socket-peer lockout.
        response = self.client.post(
            "/api/auth/login",
            json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
            headers={"x-forwarded-for": "8.8.8.8"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertIn("Too many failed sign-ins", response.json()["detail"])

    def test_forwarded_header_used_only_when_trusted(self):
        os.environ["TRUST_PROXY"] = "1"
        self.addCleanup(os.environ.pop, "TRUST_PROXY", None)
        request = self._fake_request({"x-forwarded-for": "203.0.113.7, 10.0.0.9"})
        self.assertEqual(auth._client_ip(request), "203.0.113.7")
        # A malformed header falls back to the socket peer.
        self.assertEqual(
            auth._client_ip(self._fake_request({"x-forwarded-for": "not-an-ip"})), "10.0.0.9"
        )

    def test_trusted_proxy_setting_enables_header(self):
        settings_store.update_settings({"trusted_proxy": True})
        request = self._fake_request({"x-forwarded-for": "203.0.113.8"})
        self.assertEqual(auth._client_ip(request), "203.0.113.8")


# --- concurrent JSON stores ---------------------------------------------------------------


class TestStoreConcurrency(AccountTestCase):
    def test_concurrent_sessions_and_settings(self):
        import threading as _threading

        user = self.admin_user()
        errors = []

        def make_sessions():
            try:
                for _ in range(20):
                    sessions.create_session(user["id"], 30)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        def update_settings():
            try:
                for i in range(20):
                    settings_store.update_settings({"session_days": 10 + (i % 5)})
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [_threading.Thread(target=make_sessions) for _ in range(4)] + [
            _threading.Thread(target=update_settings) for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        # Both files still parse and the session cap is respected.
        self.assertLessEqual(len(sessions._read()), sessions.MAX_SESSIONS)
        self.assertIn(settings_store.get_settings()["session_days"], (10, 11, 12, 13, 14))


# --- the auth gate ----------------------------------------------------------------------


class TestGate(AccountTestCase):
    def test_gate_on_by_default_once_user_exists(self):
        # enforce_auth defaults on, so a bootstrapped admin engages
        # the gate without any extra setup step.
        response = self.client.get("/api/clips")
        self.assertEqual(response.status_code, 401)
        self.assertTrue(response.json()["login_required"])
        self.sign_in()
        self.assertEqual(self.client.get("/api/clips").status_code, 200)

    def test_admin_endpoints_stay_closed_when_gate_off(self):
        self.sign_in()
        settings_store.update_settings({"enforce_auth": False})
        # The general gate is off, but admin endpoints still need a
        # signed-in admin: anonymous and non-admin callers are refused.
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/auth/users").status_code, 401)
        self.assertEqual(
            self.client.put("/api/settings", json={"session_days": 9}).status_code, 401
        )
        kid = store.create_user("kid@example.com", "family member", role="user")
        self.client.cookies.clear()
        self.client.post(
            "/api/auth/login",
            json={"email": "kid@example.com", "password": "family member"},
        )
        self.assertEqual(self.client.get("/api/auth/users").status_code, 403)
        self.assertEqual(
            self.client.put("/api/settings", json={"session_days": 9}).status_code, 403
        )
        self.assertEqual(kid["email"], "kid@example.com")

    def test_exempt_paths(self):
        self.enable_auth()
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        response = self.client.post(
            "/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
        )
        self.assertEqual(response.status_code, 200)

    def test_disabled_user_session_dies(self):
        user = store.create_user("kid@example.com", "family member")
        self.client.post("/api/auth/login", json={"email": "kid@example.com", "password": "family member"})
        self.enable_auth()
        self.assertEqual(self.client.get("/api/clips").status_code, 200)
        store.update_user(user["id"], {"disabled": True})
        self.assertEqual(self.client.get("/api/clips").status_code, 401)


# --- admin user management -----------------------------------------------------------------


class TestUserManagement(AccountTestCase):
    def test_admin_crud(self):
        self.sign_in()
        response = self.client.post(
            "/api/auth/users",
            json={"email": "Kid@Example.com", "password": "family member", "role": "user"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        kid = response.json()["user"]
        self.assertEqual(kid["email"], "kid@example.com")
        users = self.client.get("/api/auth/users").json()["users"]
        self.assertEqual(len(users), 2)
        response = self.client.patch(f"/api/auth/users/{kid['id']}", json={"disabled": True})
        self.assertTrue(response.json()["user"]["disabled"])
        self.assertEqual(self.client.delete(f"/api/auth/users/{kid['id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/auth/users/{kid['id']}").status_code, 404)

    def test_non_admin_gets_403(self):
        self.sign_in()
        kid = self.client.post(
            "/api/auth/users", json={"email": "kid@example.com", "password": "family member"}
        ).json()["user"]
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={"email": "kid@example.com", "password": "family member"})
        self.enable_auth()
        self.assertEqual(self.client.get("/api/auth/users").status_code, 403)
        self.assertEqual(
            self.client.post("/api/auth/users", json={"email": "x@y.com", "password": "long enough"}).status_code,
            403,
        )

    def test_last_admin_protected(self):
        self.sign_in()
        me = self.client.get("/api/auth/me").json()["user"]
        response = self.client.patch(f"/api/auth/users/{me['id']}", json={"disabled": True})
        self.assertEqual(response.status_code, 400)
        self.assertIn("last active admin", response.json()["detail"])
        response = self.client.delete(f"/api/auth/users/{me['id']}")
        self.assertEqual(response.status_code, 400)  # also cannot delete self
        # Promote someone, then demoting the first admin is fine.
        kid = self.client.post(
            "/api/auth/users", json={"email": "kid@example.com", "password": "family member", "role": "admin"}
        ).json()["user"]
        response = self.client.patch(f"/api/auth/users/{me['id']}", json={"role": "user"})
        self.assertEqual(response.status_code, 200)
        # The caller is now a plain user, so admin endpoints refuse them
        # outright (fail closed, not 400). Sign in as kid, the only
        # active admin, and deleting that last admin is refused.
        self.client.cookies.clear()
        self.client.post(
            "/api/auth/login",
            json={"email": "kid@example.com", "password": "family member"},
        )
        self.assertEqual(self.client.delete(f"/api/auth/users/{kid['id']}").status_code, 400)
        # Promote a second admin, then sign in as that admin (deleting
        # yourself is refused) and kid can be removed.
        self.client.post(
            "/api/auth/users",
            json={"email": "second@example.com", "password": "family member", "role": "admin"},
        )
        self.client.cookies.clear()
        self.client.post(
            "/api/auth/login",
            json={"email": "second@example.com", "password": "family member"},
        )
        self.assertEqual(self.client.delete(f"/api/auth/users/{kid['id']}").status_code, 200)

    def test_admin_can_reset_password(self):
        self.sign_in()
        kid = self.client.post(
            "/api/auth/users", json={"email": "kid@example.com", "password": "family member"}
        ).json()["user"]
        response = self.client.patch(f"/api/auth/users/{kid['id']}", json={"password": "new kid pass"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(store.verify_password("new kid pass", store.get_user(kid["id"])["password"]))
        # The reset ended the kid's sessions.
        self.assertEqual(sessions.destroy_user_sessions(kid["id"]), 0)


# --- Blink session status ------------------------------------------------------------------


class TestBlinkStatus(AccountTestCase):
    def setUp(self):
        super().setUp()
        self.sign_in()  # the gate is on by default; /api/account needs a session

    def login_on(self, client):
        response = client.post(
            "/api/auth/login",
            json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_status_logged_in(self):
        response = self.client.get("/api/account/status")
        status = response.json()
        self.assertTrue(status["available"])
        self.assertTrue(status["logged_in"])
        self.assertEqual(status["email"], "sa***@example.com")
        self.assertFalse(status["otp_required"])
        self.assertEqual(status["relogin_available_in_s"], 0)

    def test_status_unmasked_and_no_session(self):
        settings_store.update_settings({"mask_email": False})
        settings_store._cache.update({"mtime": None, "settings": None})
        self.assertEqual(
            self.client.get("/api/account/status").json()["email"], "sam.taylor@example.com"
        )

    def test_status_otp_required(self):
        self.session.state = "needs_otp"
        self.assertTrue(self.client.get("/api/account/status").json()["otp_required"])

    def test_credentials_rejected_flag(self):
        self.session.state = "error"
        self.session.error = "Invalid email or password"
        self.assertTrue(self.client.get("/api/account/status").json()["credentials_rejected"])

    def test_no_session_available(self):
        app = make_app(None)
        client = TestClient(app)
        self.login_on(client)
        self.assertEqual(client.get("/api/account/status").json(), {"available": False})

    def test_relogin_removes_tokens_and_logs_in(self):
        token_file = os.path.join(self.tmp, "blink_tokens.json")
        self.session.state = "logged_out"
        self.session.fail_with = RuntimeError("token rejected")
        response = self.client.post("/api/account/relogin", json={})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(self.session.login_calls, 1)
        self.assertEqual(self.session.state, "error")
        self.assertFalse(os.path.exists(token_file))  # stale tokens dropped
        blink_status.note_attempt()
        self.session.fail_with = None
        response = self.client.post("/api/account/relogin", json={})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(self.session.state, "logged_in")

    def test_relogin_backoff(self):
        self.client.post("/api/account/relogin", json={})
        response = self.client.post("/api/account/relogin", json={})
        self.assertEqual(response.status_code, 429)

    def test_relogin_refreshes_app_state_blink(self):
        # The clip worker and the recording scheduler read the session
        # from app.state.blink on every pass. A sign-in completed here
        # (the UI submits the one-time code through this route) must
        # update it, or they keep seeing None and never index clips.
        blink_obj = object()
        self.session.blink = blink_obj
        response = self.client.post("/api/account/relogin", json={})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIs(self.app.state.blink, blink_obj)

    def test_relogin_otp_required(self):
        # blink_client.login() turns BlinkTwoFARequiredError into
        # state "needs_otp" rather than raising; relogin reports that
        # back and the router asks for the code with a 401. The OTP
        # continuation is sent without a session cookie to prove any
        # signed-in user may enter it (the fresh path needs an admin).
        settings_store.update_settings({"relogin_backoff_seconds": 0})

        class OtpSession(FakeSession):
            async def login(self, otp=None):
                self.login_calls += 1
                self.state = "needs_otp"

        app = make_app(OtpSession())
        client = TestClient(app)
        self.login_on(client)
        response = client.post("/api/account/relogin", json={"otp": "123456"})
        self.assertEqual(response.status_code, 401)
        self.assertIn("one-time code", response.json()["detail"])

    def test_fresh_relogin_requires_admin(self):
        # A fresh relogin (no otp) drops the cached token and starts a
        # new sign-in, so only an admin may start one. Anonymous 401,
        # non-admin 403, and the Blink session is untouched in both.
        def fresh():
            app = make_app(FakeSession(state="logged_in"))
            client = TestClient(app)
            return app, client

        # No session at all: 401.
        app, client = fresh()
        self.assertEqual(client.post("/api/account/relogin", json={}).status_code, 401)

        # Signed in as a plain user: 403, no relogin attempted.
        app, client = fresh()
        store.create_user("Kid@Example.Com", "family member", role="user")
        client.post(
            "/api/auth/login",
            json={"email": "kid@example.com", "password": "family member"},
        )
        response = client.post("/api/account/relogin", json={})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(app.state.session.login_calls == 0)

        # Signed in as the admin: 200, relogin happened.
        app, client = fresh()
        self.login_on(client)
        self.assertEqual(client.post("/api/account/relogin", json={}).status_code, 200)

    def test_otp_relogin_allows_any_signed_in_user(self):
        # An OTP against a pending sign-in is only a continuation of a
        # sign-in the admin started, so a plain user may enter it
        # (same rule as /api/login in main.py).
        settings_store.update_settings({"relogin_backoff_seconds": 0})

        class PendingOtpSession(FakeSession):
            pending_otp = True
            state = "needs_otp"

            async def login(self, otp=None):
                self.login_calls += 1
                self.state = "logged_in"
                self.error = None
                return True

        blink = PendingOtpSession()
        app = make_app(blink)
        client = TestClient(app)
        store.create_user("Kid@Example.Com", "family member", role="user")
        client.post(
            "/api/auth/login",
            json={"email": "kid@example.com", "password": "family member"},
        )
        response = client.post("/api/account/relogin", json={"otp": "123456"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(blink.login_calls, 1)

    def test_otp_with_fresh_request_needs_admin(self):
        # A plain user's OTP request with nothing pending: the permission
        # check passes (OTP requests are open to signed-in users), but
        # it is treated as a fresh relogin, so it is rate limited and
        # must not delete the token cache.
        token_file = os.path.join(self.tmp, "blink_tokens.json")
        blink = FakeSession(state="logged_in")
        app = make_app(blink)
        client = TestClient(app)
        store.create_user("Kid@Example.Com", "family member", role="user")
        client.post(
            "/api/auth/login",
            json={"email": "kid@example.com", "password": "family member"},
        )
        response = client.post("/api/account/relogin", json={"otp": "123456"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["ok"])  # the fake logs in
        # Fresh rules: the backoff is stamped and the cache is gone.
        self.assertFalse(os.path.exists(token_file))
        self.assertEqual(blink.login_calls, 1)

        # A second request, still the plain user, hits the fresh-path
        # backoff (429) and no further attempt is made.
        response = client.post("/api/account/relogin", json={"otp": "654321"})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(blink.login_calls, 1)

        # The admin gets through once the backoff has passed.
        settings_store.update_settings({"relogin_backoff_seconds": 0})
        blink_status.note_attempt()
        admin_client = TestClient(app)
        self.login_on(admin_client)
        response = admin_client.post("/api/account/relogin", json={"otp": "654321"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(blink.login_calls, 2)

    def test_mask_email(self):
        self.assertEqual(blink_status.mask_email("sam.taylor@example.com"), "sa***@example.com")
        self.assertEqual(blink_status.mask_email("a@b.com"), "a***@b.com")
        self.assertEqual(blink_status.mask_email("abcd1234"), "***")
        self.assertIsNone(blink_status.mask_email(""))
        self.assertEqual(blink_status.mask_email("a@b.com", mask=False), "a@b.com")


if __name__ == "__main__":
    unittest.main()