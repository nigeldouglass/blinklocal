"""Tests for the AI router's admin gate (CODE-REVIEW-2 finding 6).

Run from the server folder:

    python3 -m unittest tests.ai.test_ai_admin -v

Any signed-in user may read the AI settings and models and run tagging
suggestions; only admins may repoint the AI server or add/remove models.
No Blink connection and no AI server calls: tagging is never invoked
here, and the model test endpoint is not exercised.
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import register_account, sessions, settings_store
from app.account import store as account_store
from app.ai import service
from app.ai import store as ai_store
from app.ai.router import router

ADMIN_EMAIL = "admin@home.lan"
ADMIN_PASSWORD = "correct horse battery"
USER_EMAIL = "member@home.lan"
USER_PASSWORD = "another good password"


class AiGateTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai-gate-test-")
        os.environ["DATA_DIR"] = self.tmp
        # the ai store reads DATA_DIR at import; point it at the temp dir
        ai_store.DATA_DIR = self.tmp
        ai_store.AI_DIR = os.path.join(self.tmp, "ai")
        ai_store.SETTINGS_FILE = os.path.join(ai_store.AI_DIR, "settings.json")
        ai_store.API_KEYS_FILE = os.path.join(ai_store.AI_DIR, "api_keys.env")
        ai_store.ensure_dirs()
        settings_store._cache.update({"mtime": None, "settings": None})

        app = FastAPI()
        register_account(app)
        app.include_router(router)
        self.client = TestClient(app)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _sign_in(self, email, password, role):
        user = account_store.create_user(email, password, role=role)
        token = sessions.create_session(user["id"], 30)
        self.client.cookies.set(sessions.COOKIE_NAME, token)
        return user

    def sign_in_admin(self):
        return self._sign_in(ADMIN_EMAIL, ADMIN_PASSWORD, "admin")

    def sign_in_user(self):
        return self._sign_in(USER_EMAIL, USER_PASSWORD, "user")


class TestNoAi(AiGateTestCase):
    """Without an AI the pages hide these; the server refuses them too."""

    def test_no_made_up_tags(self):
        self.sign_in_admin()
        with mock.patch.dict(os.environ):
            os.environ.pop("AI_MOCK", None)
            self.assertFalse(service.is_set_up())
            with mock.patch.object(service, "tag_clip") as asked:
                for path in ("tag/1", "refresh/1", "backfill"):
                    got = self.client.post("/api/ai/" + path, json={})
                    self.assertEqual(got.status_code, 409, path)
                    self.assertIn("No AI is set up", got.json()["detail"])
            asked.assert_not_called()

    def test_an_ai_at_home_or_the_test_mode_counts(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("AI_MOCK", None)
            ai_store.update_settings({"ai_server_url": "http://192.168.1.50:8080"})
            self.assertTrue(service.is_set_up())
            ai_store.update_settings({"mode": "mock"})
            self.assertFalse(service.is_set_up())
            os.environ["AI_MOCK"] = "1"
            self.assertTrue(service.is_set_up())


class TestAdminGate(AiGateTestCase):
    def test_anonymous_is_refused(self):
        # gate is on by default once a user exists; with nobody signed
        # in, mutations are 401 before the admin check
        self.sign_in_user()
        self.client.cookies.clear()
        self.assertEqual(
            self.client.put("/api/ai/settings",
                            json={"ai_server_url": "http://192.168.1.50:8080/v1"}).status_code,
            401)

    def test_non_admin_cannot_repoint_server(self):
        self.sign_in_user()
        response = self.client.put(
            "/api/ai/settings", json={"ai_server_url": "http://10.0.0.9:9/v1"})
        self.assertEqual(response.status_code, 403)
        # and the server was not changed
        self.assertEqual(ai_store.load_settings()["ai_server_url"], "")

    def test_non_admin_cannot_add_model(self):
        self.sign_in_user()
        response = self.client.post("/api/ai/models", json={
            "name": "sneaky", "provider": "x",
            "endpoint": "http://10.0.0.9:9/v1/chat/completions"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(ai_store.load_settings()["models"], [])

    def test_non_admin_cannot_delete_model(self):
        self.sign_in_admin()
        self.client.post("/api/ai/models",
                         json={"name": "qwen2-vl", "provider": "local"})
        self.sign_in_user()
        response = self.client.delete("/api/ai/models/qwen2-vl")
        self.assertEqual(response.status_code, 403)
        self.assertIsNotNone(ai_store.get_model("qwen2-vl"))

    def test_non_admin_can_read(self):
        self.sign_in_user()
        self.assertEqual(self.client.get("/api/ai/settings").status_code, 200)
        self.assertEqual(self.client.get("/api/ai/models").status_code, 200)
        self.assertEqual(self.client.get("/api/ai/tags").status_code, 200)

    def test_admin_can_change_settings_and_models(self):
        self.sign_in_admin()
        response = self.client.put(
            "/api/ai/settings", json={"ai_server_url": "http://192.168.1.50:8080/v1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            ai_store.load_settings()["ai_server_url"], "http://192.168.1.50:8080/v1")
        response = self.client.post("/api/ai/models", json={
            "name": "qwen2-vl", "provider": "local",
            "endpoint": "http://192.168.1.50:8080/v1/chat/completions"})
        self.assertEqual(response.status_code, 201)
        response = self.client.delete("/api/ai/models/qwen2-vl")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(ai_store.get_model("qwen2-vl"))


if __name__ == "__main__":
    unittest.main()