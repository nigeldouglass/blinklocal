"""Local-only checks for AI endpoints (no network, no real AI/Blink).

Run: python3 -m unittest tests.ai.test_ai_local
     (from server/)
"""
import os
import sys
import tempfile
import unittest
from unittest import mock


from app.ai import service, store  # noqa: E402


class LocalHostTests(unittest.TestCase):
    def test_loopback(self):
        for host in ("127.0.0.1", "127.53.0.9", "::1", "localhost",
                     "localhost.", "::ffff:127.0.0.1"):
            self.assertTrue(store.is_local_host(host), host)

    def test_rfc1918_and_boundaries(self):
        for host in ("10.0.0.1", "10.255.255.254", "172.16.0.1",
                     "172.31.255.254", "192.168.0.1", "192.168.255.254"):
            self.assertTrue(store.is_local_host(host), host)
        for host in ("172.15.0.1", "172.32.0.1", "192.167.0.1",
                     "192.169.0.1", "11.0.0.1"):
            self.assertFalse(store.is_local_host(host), host)

    def test_link_local(self):
        for host in ("169.254.1.2", "fe80::1", "FE80::abcd:1"):
            self.assertTrue(store.is_local_host(host), host)

    def test_public_and_special_rejected(self):
        for host in ("8.8.8.8", "203.0.113.9", "1.2.3.4", "0.0.0.0",
                     "::", "224.0.0.1", "api.openai.com", "example.com",
                     "ollama.example.com", "", "999.1.1.1", "127.0.0.1.evil.com"):
            self.assertFalse(store.is_local_host(host), host)

    def test_lan_mdns_names(self):
        self.assertTrue(store.is_local_host("ai-server.local"))
        self.assertTrue(store.is_local_host("nas.local"))
        self.assertFalse(store.is_local_host(".local"))
        self.assertFalse(store.is_local_host("evil.local.example.com"))


class LocalUrlTests(unittest.TestCase):
    def test_accepts_local(self):
        for url in ("http://127.0.0.1:8080/v1", "https://10.0.0.5:11434/v1/chat/completions",
                    "http://192.168.1.9/tag", "http://[::1]:8080/v1",
                    "http://[fe80::1%lo0]/v1", "http://ai-server.local:8080/v1"):
            self.assertEqual(store.validate_local_url(url), url.strip())

    def test_rejects_public(self):
        for url in ("http://8.8.8.8/v1", "https://api.openai.com/v1",
                    "http://example.com:8080/v1", "http://203.0.113.9/tag"):
            with self.assertRaises(store.SettingsError, msg=url):
                store.validate_local_url(url)
            self.assertFalse(store.is_local_url(url))

    def test_rejects_malformed(self):
        for url in ("", "   ", None, 42, "ftp://127.0.0.1/v1",
                    "127.0.0.1:8080/v1", "//127.0.0.1/v1", "http://",
                    "http:///v1", "http://user:pw@127.0.0.1/v1",
                    "http://127.0.0.1:99999/v1", "http://127.0.0.1:0/v1",
                    "http://127.0.0.1/v1#frag", "http://127.0.0.1:80 80/v1"):
            with self.assertRaises(store.SettingsError, msg=repr(url)):
                store.validate_local_url(url)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = (store.AI_DIR, store.SETTINGS_FILE, store.API_KEYS_FILE)
        store.AI_DIR = os.path.join(self.tmp.name, "ai")
        store.SETTINGS_FILE = os.path.join(store.AI_DIR, "settings.json")
        store.API_KEYS_FILE = os.path.join(store.AI_DIR, "api_keys.env")

    def tearDown(self):
        store.AI_DIR, store.SETTINGS_FILE, store.API_KEYS_FILE = self._saved
        self.tmp.cleanup()

    def test_shipped_defaults_are_blank(self):
        self.assertEqual(store.DEFAULTS["ai_server_url"], "")
        self.assertEqual(store.DEFAULTS["models"], [])
        self.assertEqual(store.load_settings()["ai_server_url"], "")

    def test_update_settings_local_and_clear(self):
        s = store.update_settings({"ai_server_url": "http://127.0.0.1:8080/v1"})
        self.assertEqual(s["ai_server_url"], "http://127.0.0.1:8080/v1")
        s = store.update_settings({"ai_server_url": ""})
        self.assertEqual(s["ai_server_url"], "")

    def test_update_settings_rejects_public_and_keeps_old(self):
        store.update_settings({"ai_server_url": "http://127.0.0.1:8080/v1"})
        with self.assertRaises(store.SettingsError):
            store.update_settings({"ai_server_url": "https://api.openai.com/v1"})
        self.assertEqual(store.load_settings()["ai_server_url"],
                         "http://127.0.0.1:8080/v1")

    def test_add_model_endpoint(self):
        entry = store.add_model({"name": "local1", "endpoint": "http://10.1.2.3:11434/v1"})
        self.assertEqual(entry["endpoint"], "http://10.1.2.3:11434/v1")
        with self.assertRaises(store.SettingsError):
            store.add_model({"name": "cloud1",
                             "endpoint": "https://api.openai.com/v1/chat/completions"})
        self.assertIsNone(store.get_model("cloud1"))

    def test_change_model_endpoint(self):
        store.add_model({"name": "m1", "endpoint": "http://127.0.0.1:8080/v1"})
        with self.assertRaises(store.SettingsError):
            store.update_model("m1", {"endpoint": "http://8.8.8.8/v1"})
        self.assertEqual(store.get_model("m1")["endpoint"], "http://127.0.0.1:8080/v1")
        store.update_model("m1", {"endpoint": ""})
        self.assertEqual(store.get_model("m1")["endpoint"], "")

    def test_add_model_plain_env_var_name_unchanged(self):
        entry = store.add_model({"name": "mtplx", "api_key_env_ref": "MTPLX_API_KEY"})
        self.assertEqual(entry["api_key_env_ref"], "MTPLX_API_KEY")
        self.assertFalse(os.path.exists(store.API_KEYS_FILE))

    def test_add_model_key_value_pasted_is_literal_key(self):
        entry = store.add_model({"name": "mtplx",
                                 "api_key_env_ref": "MTPLX_API_KEY=abcd1234"})
        self.assertNotIn("abcd1234", entry["api_key_env_ref"])
        self.assertTrue(entry["api_key_env_ref"].startswith("AI_KEY_"))
        self.assertEqual(store.lookup_api_key(entry["api_key_env_ref"]), "abcd1234")
        with open(store.API_KEYS_FILE) as f:
            self.assertIn("abcd1234", f.read())
        # the raw key never lands in settings.json
        with open(store.SETTINGS_FILE) as f:
            self.assertNotIn("abcd1234", f.read())

    def test_add_model_bare_equals_prefix_is_literal_key(self):
        entry = store.add_model({"name": "mtplx2", "api_key_env_ref": "=secret123"})
        self.assertEqual(store.lookup_api_key(entry["api_key_env_ref"]), "secret123")


class EgressGuardTests(unittest.TestCase):
    def test_post_json_refuses_public_without_network(self):
        with mock.patch.object(service.urllib.request, "urlopen",
                               side_effect=AssertionError("network touched")) as opened:
            with self.assertRaises(service.TaggingError):
                service._post_json("https://api.openai.com/v1/chat/completions",
                                   {"x": 1})
        opened.assert_not_called()

    def test_post_json_refuses_malformed_without_network(self):
        with mock.patch.object(service.urllib.request, "urlopen",
                               side_effect=AssertionError("network touched")):
            with self.assertRaises(service.TaggingError):
                service._post_json("not-a-url", {"x": 1})


if __name__ == "__main__":
    unittest.main()
