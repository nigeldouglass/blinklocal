"""Preferences belong to the person signed in and follow them around."""

import unittest

from fastapi.testclient import TestClient

from app.account import store
from tests.account import test_account
from tests.account.test_account import make_app


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        import os, shutil, tempfile
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        old = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = tmp
        self.addCleanup(lambda: os.environ.__setitem__("DATA_DIR", old)
                        if old else os.environ.pop("DATA_DIR", None))
        self.app = make_app(test_account.FakeSession())
        for name in ("one", "two"):
            store.create_user(name + "@example.com", "family member", role="user")

    def client(self, name):
        client = TestClient(self.app)
        client.post("/api/auth/login", json={"email": name + "@example.com",
                                             "password": "family member"})
        return client

    def moments(self, name):
        return self.client(name).get("/api/auth/me").json()["user"]["preferences"]["moments"]

    def test_moments_is_on_until_turned_off_and_only_for_that_person(self):
        self.assertTrue(self.moments("one"))
        reply = self.client("one").put("/api/auth/preferences", json={"moments": False})
        self.assertEqual((reply.status_code, reply.json()), (200, {"moments": False, "moments_cameras": True, "moments_gap": 45}))
        self.assertFalse(self.moments("one"))
        self.assertTrue(self.moments("two"))

    def test_bad_values_and_strangers_are_refused(self):
        one = self.client("one")
        self.assertEqual(one.put("/api/auth/preferences", json={"role": True}).status_code, 400)
        self.assertEqual(one.put("/api/auth/preferences", json={"moments": "no"}).status_code, 400)
        for gap in (True, 44, "45", 45.0, None):
            self.assertEqual(one.put("/api/auth/preferences", json={"moments_gap": gap}).status_code, 400, gap)
        self.assertEqual(one.put("/api/auth/preferences", json={"moments_gap": 120}).json()["moments_gap"], 120)
        self.assertEqual(TestClient(self.app).put(
            "/api/auth/preferences", json={"moments": False}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
