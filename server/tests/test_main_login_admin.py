"""Admin-only Blink login/logout endpoints in main.py.

blinkpy is never called: session.login is stubbed and the app-user
lookup is replaced by a header-driven fake. No real Blink login.
"""

import os
import tempfile
import unittest

# Always a private temp dir, even when the suite is run with an
# external DATA_DIR (e.g. DATA_DIR=../data): the logout test calls
# POST /api/logout, which deletes the token cache for DATA_DIR, and
# that must never be the developer's real data directory.
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="blink-main-test-")

from fastapi.testclient import TestClient

from app import main
from app.account import auth as account_auth
from app.blink_client import session


class TestBlinkLoginAdmin(unittest.TestCase):
    def setUp(self):
        self._current_user = account_auth.current_user
        self._login = session.login
        self.calls = []

        async def fake_login(otp=None, startup=False):
            self.calls.append(otp)
            session.state = "needs_otp" if otp is None else "logged_in"
            return True

        session.login = fake_login
        session._pending = None
        session.state = "logged_out"
        self.client = TestClient(main.app, raise_server_exceptions=False)

    def tearDown(self):
        account_auth.current_user = self._current_user
        session.login = self._login
        session._pending = None

    def _as_user(self, role):
        account_auth.current_user = lambda request: (
            {"role": role, "email": "test@example.com"} if role else None
        )

    def test_start_login_requires_admin(self):
        self._as_user(None)
        self.assertEqual(self.client.post("/api/login", json={}).status_code, 401)
        self._as_user("user")
        self.assertEqual(self.client.post("/api/login", json={}).status_code, 403)
        self.assertEqual(self.calls, [])
        self._as_user("admin")
        self.assertEqual(self.client.post("/api/login", json={}).status_code, 200)
        self.assertEqual(self.calls, [None])

    def test_otp_for_pending_login_allows_any_signed_in_user(self):
        session.state = "needs_otp"
        session._pending = object()  # pending_otp is True
        self._as_user(None)
        self.assertEqual(self.client.post("/api/login", json={"otp": "123456"}).status_code, 401)
        self._as_user("user")
        self.assertEqual(self.client.post("/api/login", json={"otp": "123456"}).status_code, 200)
        self.assertEqual(self.calls, ["123456"])

    def test_otp_without_pending_requires_admin(self):
        self._as_user("user")
        self.assertEqual(self.client.post("/api/login", json={"otp": "123456"}).status_code, 403)
        self.assertEqual(self.calls, [])

    def test_logout_requires_admin_and_clears_pending(self):
        session.state = "needs_otp"
        session._pending = object()
        self._as_user("user")
        self.assertEqual(self.client.post("/api/logout").status_code, 403)
        self.assertIsNotNone(session._pending)
        self._as_user("admin")
        self.assertEqual(self.client.post("/api/logout").status_code, 200)
        self.assertIsNone(session._pending)
        self.assertEqual(session.state, "logged_out")


if __name__ == "__main__":
    unittest.main()
