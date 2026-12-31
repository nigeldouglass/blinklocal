"""The list of models a service reports, and the picture test."""

import base64
import json
import threading
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import auth
from app.ai import models, router, service, store
from tests.ai.test_model_edit import Base

KEY = "sk-secret-123"


class ApiBase(Base):
    def setUp(self):
        super().setUp()
        self.app = FastAPI()
        self.app.include_router(getattr(router, "router", router))
        self.app.dependency_overrides[auth.require_admin] = lambda: {}
        self.client = TestClient(self.app)

    def listed(self, **body):
        return self.client.post("/api/ai/models/available", json=body)


class FakeOnline:
    """Stands in for the opener; keeps what was asked."""

    def __init__(self, reply, status=200):
        self.reply, self.status, self.seen = reply, status, []

    def __call__(self, *handlers):
        self.handlers = handlers
        return self

    def open(self, req, timeout=None):
        self.seen.append((req.full_url, dict(req.header_items())))
        body = json.dumps(self.reply).encode()
        if self.status != 200:
            raise models.urllib.error.HTTPError(
                req.full_url, self.status, "x", {}, __import__("io").BytesIO(body))
        r = mock.MagicMock()
        r.__enter__.return_value.read.return_value = body
        return r


class ListTests(ApiBase):
    def online(self, service_id, reply, status=200, key=KEY, **more):
        fake = FakeOnline(reply, status)
        with mock.patch.object(models.urllib.request, "build_opener", fake):
            return self.listed(service=service_id, api_key=key, **more), fake

    def test_each_service(self):
        for which, row, header in (
            ("openai", {"id": "gpt-x"}, "Authorization"),
            ("google", {"id": "models/gemini-x"}, "Authorization"),
            ("anthropic", {"id": "claude-x", "display_name": "Claude X",
                           "capabilities": {"image_input": {"supported": True}}}, "X-api-key"),
            ("openrouter", {"id": "a/b:free", "architecture": {"input_modalities": ["text", "image"]}}, "Authorization"),
        ):
            r, fake = self.online(which, {"data": [row]})
            self.assertEqual(r.json()["models"][0]["id"], row["id"].replace("models/", ""))
            url, headers = fake.seen[0]
            self.assertEqual(url, store.ONLINE_SERVICES[which]["models"])
            self.assertIn(KEY, headers[header])
            self.assertIn(service._NoRedirect, fake.handlers)

    def test_leaves_out_only_what_the_service_rules_out(self):
        r, _ = self.online("openrouter", {"data": [
            {"id": "words", "architecture": {"input_modalities": ["text"]}},
            {"id": "unsaid"}, {"id": "bad name"}, "junk"]})
        self.assertEqual([m["id"] for m in r.json()["models"]], ["unsaid"])
        r, _ = self.online("anthropic", {"data": [
            {"id": "old", "lifecycle": "retired"},
            {"id": "blind", "capabilities": {"image_input": {"supported": False}}}]})
        self.assertEqual(r.json()["models"], [])

    def test_typed_key_is_not_kept_or_repeated(self):
        for status in (401, 400, 500):
            r, _ = self.online("openai", {"error": {"message": "bad key " + KEY}}, status)
            self.assertEqual(r.status_code, 502)
            self.assertNotIn(KEY, r.text)
        r, fake = self.online("openai", {}, key=KEY + "\nx")
        self.assertEqual((r.status_code, fake.seen), (502, []))
        self.assertNotIn(KEY, r.text)
        self.assertFalse(__import__("os").path.exists(store.API_KEYS_FILE))

    def test_saved_key_goes_only_where_it_belongs(self):
        store.add_model({"name": "big", "service": "openai", "api_key": KEY})
        r, fake = self.online("openai", {"data": []}, key="", name="big")
        self.assertIn(KEY, fake.seen[0][1]["Authorization"])
        r, fake = self.online("google", {"data": []}, key="", name="big")
        self.assertEqual((r.status_code, fake.seen), (502, []))
        store.add_model({"name": "home", "endpoint": "http://127.0.0.1:1/v1", "api_key": KEY})
        r, fake = self.online("", {"data": []}, key="", name="home", endpoint="http://127.0.0.1:1")
        self.assertEqual(fake.seen[0][0], "http://127.0.0.1:1/v1/models")
        self.assertIn("Authorization", fake.seen[0][1])
        r, fake = self.online("", {"data": []}, key="", name="home", endpoint="http://127.0.0.1:2")
        self.assertNotIn("Authorization", fake.seen[0][1])

    def test_addresses(self):
        r, fake = self.online("", {}, endpoint="https://example.com/v1")
        self.assertEqual((r.status_code, fake.seen), (400, []))
        self.assertEqual(self.online("elsewhere", {})[0].status_code, 400)
        self.assertEqual(self.online("", {}, endpoint="")[0].status_code, 502)

    def test_admin_only(self):
        self.app.dependency_overrides.clear()
        self.assertIn(self.listed(service="openai").status_code, (401, 403))

    def test_redirects_are_not_followed(self):
        asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.do_GET()

            def log_message(self, *a):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        self.assertEqual(self.listed(endpoint=base, api_key=KEY).status_code, 502)
        self.assertEqual(service._post_json(base + "/x", {})[0], 302)
        self.assertEqual(asked, ["/v1/models", "/x"])


class PictureTests(ApiBase):
    def setUp(self):
        super().setUp()
        store.add_model({"name": "eye", "endpoint": "http://127.0.0.1:1"})
        p = mock.patch.object(models.random, "sample", return_value=["4", "7"])
        p.start()
        self.addCleanup(p.stop)

    def run_test(self, *replies):
        with mock.patch.object(service, "_post_json", side_effect=replies) as post:
            r = self.client.post("/api/ai/models/eye/test")
        self.post = post
        return r

    @staticmethod
    def says(text):
        return 200, json.dumps({"choices": [{"message": {"content": text}}]})

    def test_reads_it(self):
        r = self.run_test(self.says("The number is 47."))
        self.assertTrue(r.json()["pictures"])
        self.assertRegex(r.json()["message"], r"^Answered in \d+\.\d s and can read pictures$")
        sent = self.post.call_args[0][1]["messages"][0]["content"][1]["image_url"]["url"]
        self.assertTrue(base64.b64decode(sent.split(",")[1]).startswith(b"\x89PNG"))

    def test_cannot_see(self):
        r = self.run_test(self.says("I can't see a picture."))
        self.assertEqual(r.json()["message"], "Answered, but can't read pictures")
        r = self.run_test((400, "no images"), self.says("ok"))
        self.assertIs(r.json()["pictures"], False)

    def test_failures_say_why(self):
        r = self.run_test((404, '{"error": {"message": "model not found"}}'), (404, "x"))
        self.assertEqual(r.status_code, 502)
        self.assertIn("model not found", r.json()["detail"])
        self.assertIn("wants an API key", self.run_test((401, "")).json()["detail"])
        self.assertEqual(self.run_test((500, "crash")).status_code, 502)
        self.assertEqual(self.post.call_count, 1)

    def test_tolerant_answers(self):
        for text in ("47", "4 7", "**47**", "Forty-seven.", "<think>74?</think>47"):
            self.assertTrue(models.says_number(text, "47"), text)
        for text in ("", "74", "ok", "seven", "447"):
            self.assertFalse(models.says_number(text, "47"), text)

    def test_the_picture_is_a_whole_png(self):
        png = base64.b64decode(models.number_picture("47").split(",")[1])
        w, h = (int.from_bytes(png[i:i + 4], "big") for i in (16, 20))
        size = int.from_bytes(png[33:37], "big")
        self.assertEqual(len(zlib.decompress(png[41:41 + size])), h * (w + 1))


if __name__ == "__main__":
    unittest.main()
