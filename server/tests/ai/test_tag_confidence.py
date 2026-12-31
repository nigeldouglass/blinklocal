"""Per-tag confidence for AI tagging.

Run from the server folder:

    python3 -m unittest tests.ai.test_tag_confidence -v

The model tagged hedgehog clips as "hedgehog" and "rat" and cat clips
as "cat" and "dog". The prompt now asks for a confidence (0-100) with
every tag and parse_ai_response drops anything under the
min_tag_confidence setting (default 70) before a tag is applied.
Bare string tags from older prompts carry no confidence and pass.
No AI server, no Blink, no network.
"""

import unittest
from unittest import mock

import app
from app.ai import service, store


class PromptTests(unittest.TestCase):
    def test_prompt_asks_for_confidence_per_tag(self):
        p = service.build_prompt({"camera": "Front Door"})
        self.assertIn('"confidence"', p)
        self.assertIn('"tag"', p)
        # the shape example must show the object form
        self.assertIn('{"tag": "cat", "confidence": 95}', p)

    def test_prompt_forbids_guessing_similar_subjects(self):
        p = service.build_prompt({"camera": "Garden"})
        self.assertIn("hedgehog", p)
        self.assertIn("rat", p)
        self.assertIn("not sure", p)

    def test_refresh_note_still_present(self):
        p = service.build_prompt({"camera": "Garden"},
                                 existing_tags=["cat", "dog"])
        self.assertIn("already recorded", p)


class ParseConfidenceTests(unittest.TestCase):
    """parse_ai_response with and without a min_confidence."""

    def parse(self, text, **kw):
        # settings are not touched: an explicit threshold or the default
        # constant is used
        with mock.patch.object(store, "load_settings",
                               return_value={"min_tag_confidence": 70}):
            return service.parse_ai_response(text, **kw)

    def test_object_tags_with_confidence(self):
        summary, tags = self.parse(
            '{"summary": "A hedgehog at night.", "tags": ['
            '{"tag": "hedgehog", "confidence": 92},'
            ' {"tag": "rat", "confidence": 30},'
            ' {"tag": "outdoor", "confidence": 80}]}')
        self.assertEqual(summary, "A hedgehog at night.")
        self.assertEqual(tags, ["hedgehog", "outdoor"])

    def test_legacy_string_tags_all_pass(self):
        _, tags = self.parse(
            '{"summary": "A cat.", "tags": ["cat", "dog", "outdoor"]}')
        self.assertEqual(tags, ["cat", "dog", "outdoor"])

    def test_fraction_confidence_read_as_percentage(self):
        _, tags = self.parse(
            '{"summary": "x", "tags": ['
            '{"tag": "car", "confidence": 0.9},'
            ' {"tag": "truck", "confidence": 0.2}]}')
        self.assertEqual(tags, ["car"])

    def test_missing_confidence_treated_as_certain(self):
        _, tags = self.parse(
            '{"summary": "x", "tags": [{"tag": "person"}]}')
        self.assertEqual(tags, ["person"])

    def test_explicit_min_confidence_wins(self):
        _, tags = self.parse(
            '{"summary": "x", "tags": ['
            '{"tag": "cat", "confidence": 75}]}',
            min_confidence=90)
        self.assertEqual(tags, [])

    def test_min_confidence_comes_from_settings(self):
        with mock.patch.object(store, "load_settings",
                               return_value={"min_tag_confidence": 85}):
            _, tags = service.parse_ai_response(
                '{"summary": "x", "tags": ['
                '{"tag": "dog", "confidence": 80},'
                ' {"tag": "cat", "confidence": 90}]}')
        self.assertEqual(tags, ["cat"])

    def test_bad_settings_value_falls_back_to_default(self):
        with mock.patch.object(store, "load_settings",
                               return_value={"min_tag_confidence": "lots"}):
            _, tags = service.parse_ai_response(
                '{"summary": "x", "tags": ['
                '{"tag": "dog", "confidence": 75}]}')
        self.assertEqual(tags, ["dog"])   # 75 >= 70 default

    def test_motion_tags_still_dropped(self):
        _, tags = self.parse(
            '{"summary": "x", "tags": ['
            '{"tag": "motion", "confidence": 100},'
            ' {"tag": "cat", "confidence": 90}]}')
        self.assertEqual(tags, ["cat"])

    def test_empty_tags_still_empty_list(self):
        summary, tags = self.parse('{"summary": "x", "tags": []}')
        self.assertEqual((summary, tags), ("x", []))


class SettingTests(unittest.TestCase):
    def test_default_is_seventy(self):
        self.assertIn("min_tag_confidence", store.DEFAULTS)
        self.assertEqual(store.DEFAULTS["min_tag_confidence"], 70)
        self.assertEqual(store.MIN_TAG_CONFIDENCE_DEFAULT, 70)

    def test_update_settings_accepts_and_validates(self):
        import tempfile, os, shutil
        tmp = tempfile.mkdtemp(prefix="ai-conf-test-")
        old = (store.SETTINGS_FILE, store.AI_DIR)
        try:
            store.AI_DIR = os.path.join(tmp, "ai")
            store.SETTINGS_FILE = os.path.join(store.AI_DIR, "settings.json")
            store.update_settings({"min_tag_confidence": 85})
            self.assertEqual(
                store.load_settings()["min_tag_confidence"], 85)
            with self.assertRaises(store.SettingsError):
                store.update_settings({"min_tag_confidence": 150})
            with self.assertRaises(store.SettingsError):
                store.update_settings({"min_tag_confidence": -1})
            with self.assertRaises(store.SettingsError):
                store.update_settings({"min_tag_confidence": "high"})
        finally:
            store.SETTINGS_FILE, store.AI_DIR = old
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()