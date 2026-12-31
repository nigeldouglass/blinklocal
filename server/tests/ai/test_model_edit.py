"""Editing models, blocked tags and what the model is told."""

import os
import tempfile
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import auth
from app.ai import router, service, store


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("AI_DIR", tmp.name),
                            ("SETTINGS_FILE", tmp.name + "/settings.json"),
                            ("API_KEYS_FILE", tmp.name + "/api_keys.env")):
            p = mock.patch.object(store, name, value)
            p.start()
            self.addCleanup(p.stop)


class ModelEditTests(Base):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(getattr(router, "router", router))
        app.dependency_overrides[auth.require_admin] = lambda: {}
        self.client = TestClient(app)
        store.add_model({"name": "one", "provider": "omlx", "api_key": "sekrit"})
        store.add_model({"name": "two"})

    def edit(self, model, **changes):
        return self.client.patch("/api/ai/models/" + model, json=changes)

    def test_rename_keeps_it_in_use_and_keeps_the_key(self):
        r = self.edit("one", name="mlx-community/Qwen3-VL:8b", provider="ollama")
        self.assertEqual(r.status_code, 200, r.text)
        s = store.load_settings()
        self.assertEqual(s["default_model"], "mlx-community/Qwen3-VL:8b")
        self.assertEqual([m["name"] for m in s["models"]],
                         ["mlx-community/Qwen3-VL:8b", "two"])
        self.assertEqual(store.lookup_api_key(r.json()["api_key_env_ref"]), "sekrit")
        r = self.edit("mlx-community%2FQwen3-VL:8b", endpoint="http://127.0.0.1:1234")
        self.assertEqual(r.json()["provider"], "ollama")

    def test_bad_changes_are_refused_and_nothing_is_saved(self):
        before = store.load_settings()
        for changes in ({"name": "two"}, {"name": ""}, {"name": "../x y"},
                        {"endpoint": "https://api.example.com"},
                        {"api_key_env_ref": "sk-abc-123"}):
            self.assertEqual(self.edit("one", **changes).status_code, 400, changes)
        self.assertEqual(self.edit("nope", provider="x").status_code, 400)
        self.assertEqual(store.load_settings(), before)

    def test_stored_key_goes_when_no_model_uses_it(self):
        ref = store.get_model("one")["api_key_env_ref"]
        self.edit("two", api_key_env_ref=ref)
        self.edit("one", api_key_env_ref="")
        self.assertEqual(store.lookup_api_key(ref), "sekrit")
        self.assertEqual(self.client.delete("/api/ai/models/two").status_code, 200)
        self.assertEqual(store.lookup_api_key(ref), "")

    def test_model_address_works_without_the_full_path(self):
        self.edit("one", endpoint="http://127.0.0.1:1234")
        seen = []
        with mock.patch.object(service, "_post_json",
                               side_effect=lambda url, *a: seen.append(url) or (200, "ok")):
            self.client.post("/api/ai/models/one/test")
        self.assertEqual(seen, ["http://127.0.0.1:1234/v1/chat/completions"])


class PromptTests(Base):
    def test_blocked_words_are_not_offered_or_kept(self):
        store.add_vocabulary_tags(["hedgehog", "wall"])
        store.update_settings({"camera_notes": "The cameras are in Wales."})
        prompt = service.build_prompt({"id": "1"}, "full_clip", frame_times=[0, 0.4])
        offered = prompt.split("this vocabulary: ")[1].split(".\n")[0].split(", ")
        self.assertIn("hedgehog", offered)
        self.assertNotIn("wall", offered)
        self.assertIn("in Wales", prompt)
        self.assertIn("0, 0.4", prompt)
        _s, tags = service.parse_ai_response(
            '{"summary": "x", "tags": ["wall", "hedgehog", "night"]}')
        self.assertEqual(tags, ["hedgehog"])
        store.update_settings({"blocked_tags": [], "camera_notes": ""})
        _s, tags = service.parse_ai_response('{"summary": "x", "tags": ["wall"]}')
        self.assertEqual(tags, ["wall"])
        self.assertNotIn("Never use these tags", service.build_prompt({"id": "1"}))


if __name__ == "__main__":
    unittest.main()
