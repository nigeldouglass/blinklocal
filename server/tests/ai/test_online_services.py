"""Models at an online service: only by choice, only to the listed address."""

import json
import unittest
from unittest import mock

from app.ai import service, store
from tests.ai.test_model_edit import Base

KEY = "k-123"


class OnlineTests(Base):
    def add(self, which="openai", name="big", **more):
        return store.add_model({"name": name, "service": which, "api_key": KEY, **more})

    def ask(self, which, reply, status=200):
        self.add(which)
        seen = {}

        class Opener:
            def open(self, req, timeout=None):
                seen.update(url=req.full_url, headers=dict(req.header_items()),
                            body=json.loads(req.data))
                if status != 200:
                    raise service.urllib.error.HTTPError(
                        req.full_url, status, "x", {},
                        __import__("io").BytesIO(json.dumps(reply).encode()))
                r = mock.MagicMock()
                r.__enter__.return_value.read.return_value = json.dumps(reply).encode()
                return r

        parts = [{"type": "text", "text": "hi"},
                 {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]
        with mock.patch.object(service.urllib.request, "build_opener",
                               return_value=Opener()):
            try:
                seen["answer"] = service.call_online(store.get_model("big"), parts)
            except service.TaggingError as exc:
                seen["error"] = exc
        return seen

    def test_openai_format(self):
        seen = self.ask("google", {"choices": [{"message": {"content": "ok"}}]})
        self.assertEqual(seen["answer"], "ok")
        self.assertTrue(seen["url"].startswith("https://generativelanguage.googleapis.com/"))
        self.assertEqual(seen["headers"]["Authorization"], "Bearer " + KEY)

    def test_anthropic_format(self):
        seen = self.ask("anthropic", {"content": [{"type": "thinking", "thinking": "hm"},
                                                  {"type": "text", "text": "ok"}]})
        self.assertEqual(seen["answer"], "ok")
        self.assertEqual(seen["headers"]["X-api-key"], KEY)
        self.assertEqual(seen["body"]["messages"][0]["content"][1]["source"],
                         {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"})

    def test_errors(self):
        self.assertIn("refused the API key",
                      str(self.ask("openai", {"error": {"message": KEY}}, 401)["error"]))
        store.remove_model("big")
        busy = self.ask("openai", {"error": {"message": "slow down"}}, 429)["error"]
        self.assertIsInstance(busy, service.RetryableTaggingError)
        self.assertIn("slow down", str(busy))

    def test_never_chosen_without_asking(self):
        self.add()
        self.assertIsNone(store.resolve_model())
        self.assertEqual(service.effective_mode(), "mock")
        store.add_model({"name": "home", "endpoint": "http://127.0.0.1:1"})
        store.update_settings({"default_model": "home"})
        store.remove_model("home")
        self.assertEqual(store.load_settings()["default_model"], "")
        store.update_settings({"default_model": "big"})
        self.assertEqual(service.effective_mode(), "openai")

    def test_key_stays_with_its_service(self):
        entry = self.add()
        self.assertNotIn(KEY, json.dumps(store.load_settings()))
        with self.assertRaises(store.SettingsError):
            store.update_model("big", {"service": "google"})
        with self.assertRaises(store.SettingsError):
            store.update_model("big", {"service": "elsewhere"})
        store.update_model("big", {"service": "google", "api_key": "k-2"})
        self.assertEqual(store.lookup_api_key(entry["api_key_env_ref"]), "k-2")
        moved = store.update_model("big", {"service": "", "endpoint": "http://127.0.0.1:1"})
        self.assertEqual(moved["api_key_env_ref"], "")
        self.assertEqual(store.lookup_api_key(entry["api_key_env_ref"]), "")

    def test_a_server_setting_cannot_be_named_as_the_key(self):
        with self.assertRaises(store.SettingsError):
            store.add_model({"name": "x", "service": "openai",
                             "api_key_env_ref": "BLINK_PASSWORD"})
        self.assertEqual(self.add(api_key_env_ref="BLINK_PASSWORD")["api_key_env_ref"],
                         "AI_KEY_BIG")
        kept = store.update_model("big", {"api_key_env_ref": "BLINK_PASSWORD"})
        self.assertEqual(kept["api_key_env_ref"], "AI_KEY_BIG")


if __name__ == "__main__":
    unittest.main()
