"""Thumbnail settings: the value chosen in the app sticks.

The bug this covers: the Settings "Capture offset" box was a plain
input with value="3" in the markup. Nothing read it, nothing saved it,
so every page load showed 3 again no matter what was typed. The fix
stores the thumbnail settings in data/settings.json
(clips/settings_store.py, the "clips" key of the shared settings file),
exposes them as GET/PUT /api/clips/settings, and reads them in
thumbnails.thumbnail_offset() so the new value is used for the next
thumbnail without a restart.

Two halves: the store and the endpoints (below), and a contract test
over the frontend source (test_settings_ai_ui.py in app/) that keeps
the Settings screen wired to them.
"""

import json
import os
import tempfile
import unittest

from app.clips import settings_store, thumbnails


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "settings.json")
        self.store = settings_store.ClipSettingsStore(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_defaults_come_from_the_environment(self):
        s = self.store.load()
        self.assertEqual(s["thumbnail"]["offset_seconds"],
                         float(os.environ.get("THUMBNAIL_OFFSET_SECONDS", "3.0")))
        self.assertTrue(s["thumbnail"]["short_clips_midpoint"])
        self.assertTrue(s["thumbnail"]["auto"])

    def test_missing_file_does_not_raise(self):
        self.assertEqual(self.store.load()["thumbnail"]["offset_seconds"], 3.0)

    def test_offset_round_trips(self):
        self.store.update({"thumbnail": {"offset_seconds": 7.5}})
        self.assertEqual(self.store.load()["thumbnail"]["offset_seconds"], 7.5)

    def test_toggles_round_trip_and_keep_the_other_values(self):
        self.store.update({"thumbnail": {"offset_seconds": 5}})
        self.store.update({"thumbnail": {"auto": False}})
        s = self.store.load()["thumbnail"]
        self.assertFalse(s["auto"])
        self.assertTrue(s["short_clips_midpoint"])
        self.assertEqual(s["offset_seconds"], 5)

    def test_offset_bounds_are_enforced(self):
        for bad in (-1, 61, "3", None, True):
            with self.assertRaises(settings_store.SettingsError):
                self.store.update({"thumbnail": {"offset_seconds": bad}})

    def test_unknown_key_is_refused_and_leaves_the_file_alone(self):
        self.store.update({"thumbnail": {"offset_seconds": 4}})
        with self.assertRaises(settings_store.SettingsError):
            self.store.update({"thumbnail": {"offset_secondz": 4}})
        with open(self.path) as f:
            self.assertEqual(json.load(f)["clips"]["thumbnail"]["offset_seconds"], 4)

    def test_a_corrupt_file_falls_back_to_defaults(self):
        with open(self.path, "w") as f:
            f.write("{not json")
        self.assertEqual(self.store.load()["thumbnail"]["offset_seconds"], 3.0)

    def test_another_feature_key_in_the_same_file_survives(self):
        with open(self.path, "w") as f:
            json.dump({"recording": {"night_only": True}}, f)
        self.store.update({"thumbnail": {"offset_seconds": 6}})
        with open(self.path) as f:
            data = json.load(f)
        self.assertTrue(data["recording"]["night_only"])
        self.assertEqual(data["clips"]["thumbnail"]["offset_seconds"], 6)


class PictureChoiceTests(unittest.TestCase):
    """Most movement is the default, but never over somebody's choice."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "settings.json")
        self.store = settings_store.ClipSettingsStore(self.path)

    def write(self, **thumb):
        with open(self.path, "w") as f:
            json.dump({"clips": {"thumbnail": thumb}}, f)

    def mode(self):
        return self.store.load()["thumbnail"]["mode"]

    def test_new_installation_and_untouched_settings_use_movement(self):
        self.assertEqual(self.mode(), "movement")
        self.write(offset_seconds=3.0, short_clips_midpoint=True, auto=False)
        self.assertEqual(self.mode(), "movement")

    def test_a_time_or_switch_somebody_chose_is_kept(self):
        self.write(offset_seconds=0.5, short_clips_midpoint=True, auto=True)
        self.assertEqual(self.mode(), "time")
        self.store.update({"thumbnail": {"auto": False}})
        self.assertEqual(self.mode(), "time")
        self.write(offset_seconds=3.0, short_clips_midpoint=False)
        self.assertEqual(self.mode(), "time")

    def test_the_choice_is_saved_and_checked(self):
        self.write(offset_seconds=0.5)
        self.store.update({"thumbnail": {"mode": "movement"}})
        self.assertEqual(self.mode(), "movement")
        self.assertEqual(self.store.load()["thumbnail"]["offset_seconds"], 0.5)
        with self.assertRaises(settings_store.SettingsError):
            self.store.update({"thumbnail": {"mode": "random"}})


class OffsetTests(unittest.TestCase):
    """thumbnail_offset() reads the stored value, not a constant."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["CLIPS_SETTINGS_FILE"] = os.path.join(self._tmp.name, "settings.json")
        settings_store._store = None

    def tearDown(self):
        os.environ.pop("CLIPS_SETTINGS_FILE", None)
        settings_store._store = None
        self._tmp.cleanup()

    def test_a_saved_offset_is_used(self):
        settings_store.update_settings({"thumbnail": {"offset_seconds": 9}})
        self.assertEqual(thumbnails.thumbnail_offset(30), 9.0)

    def test_offset_is_capped_by_the_clip_length(self):
        settings_store.update_settings({"thumbnail": {"offset_seconds": 9}})
        self.assertEqual(thumbnails.thumbnail_offset(4), 2.0)   # midpoint of 4 s

    def test_short_clips_switch_off_gives_the_plain_offset(self):
        settings_store.update_settings({"thumbnail": {
            "offset_seconds": 2, "short_clips_midpoint": False}})
        self.assertEqual(thumbnails.thumbnail_offset(3), 2.0)


try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


@unittest.skipUnless(HAS_FASTAPI, "fastapi not installed")
class SettingsEndpointTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["CLIPS_SETTINGS_FILE"] = os.path.join(self._tmp.name, "settings.json")
        settings_store._store = None

        from app.clips.router import create_router

        app = FastAPI()
        app.state.clip_store = None
        app.state.blink = None
        app.include_router(create_router())
        from app.account import auth
        app.dependency_overrides[auth.require_admin] = lambda: {}
        self.client = TestClient(app)

    def tearDown(self):
        os.environ.pop("CLIPS_SETTINGS_FILE", None)
        settings_store._store = None
        self._tmp.cleanup()

    def test_get_returns_defaults(self):
        r = self.client.get("/api/clips/settings")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["thumbnail"]["offset_seconds"], 3.0)

    def test_put_saves_and_the_next_get_agrees(self):
        r = self.client.put("/api/clips/settings",
                            json={"thumbnail": {"offset_seconds": 8}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["thumbnail"]["offset_seconds"], 8)
        self.assertEqual(
            self.client.get("/api/clips/settings").json()["thumbnail"]["offset_seconds"],
            8)

    def test_put_refuses_a_bad_value(self):
        r = self.client.put("/api/clips/settings",
                            json={"thumbnail": {"offset_seconds": 999}})
        self.assertEqual(r.status_code, 400)
        self.assertIn("between", r.json()["detail"])

    def test_settings_is_not_read_as_a_clip_id(self):
        # /{clip_id} is registered after /settings; if the order slipped,
        # a GET would come back as a 404 for a missing clip instead.
        r = self.client.get("/api/clips/settings")
        self.assertNotEqual(r.status_code, 404)


if __name__ == "__main__":
    unittest.main()