"""Router smoke tests over the whole /api/recording surface. Skipped
when fastapi or httpx is not installed. Run from the server folder:

    python3 -m unittest tests.recording.test_recording_router -v
"""

import os
import tempfile
import unittest

from app.clips.store import ClipStore
from app.recording.router import create_router
from app.recording.settings_store import RecordingSettingsStore
from app.recording.state import RecordingState

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


class FakeScheduler:
    def __init__(self):
        self.passes = []

    def pass_once(self, force_refresh=False):
        self.passes.append(force_refresh)
        return {"queued": 0, "refreshed": False, "cleanup": None}


@unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
class RecordingRouterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ClipStore(os.path.join(self.tmp.name, "clips"),
                               os.path.join(self.tmp.name, "index.json"))
        self.settings = RecordingSettingsStore(
            os.path.join(self.tmp.name, "settings.json"))
        self.state = RecordingState(
            os.path.join(self.tmp.name, "recording", "state.json"))
        self.scheduler = FakeScheduler()

        app = FastAPI()
        app.include_router(create_router(settings_store=self.settings,
                                         state=self.state,
                                         get_scheduler=lambda: self.scheduler))
        app.state.clip_store = self.store
        from app.account import auth
        app.dependency_overrides[auth.require_admin] = lambda: {}
        self.client = TestClient(app, raise_server_exceptions=False)

    def cache_clip(self, clip_id, size=2048):
        path = self.store.clip_path(clip_id)
        with open(path, "wb") as f:
            f.write(b"x" * size)
        self.store.update(clip_id, state="done", cached=True)

    # -- settings -----------------------------------------------------

    def test_get_settings_returns_defaults(self):
        r = self.client.get("/api/recording/settings")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["auto_cache"]["enabled"])

    def test_put_settings_merges_and_persists(self):
        r = self.client.put("/api/recording/settings",
                            json={"auto_cache": {"enabled": True}})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["auto_cache"]["enabled"])
        r = self.client.get("/api/recording/settings")
        self.assertTrue(r.json()["auto_cache"]["enabled"])

    def test_put_settings_rejects_invalid(self):
        r = self.client.put(
            "/api/recording/settings",
            json={"schedules": [{"camera": "Front", "start": "nope",
                                 "end": "18:00"}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("start", r.json()["detail"])

    # -- watchlist ----------------------------------------------------

    def test_watchlist_counts_and_cameras(self):
        self.store.merge_manifest([
            {"id": 1, "camera": "Driveway", "timestamp": "2026-12-28T08:00:00",
             "size": 100},
            {"id": 2, "camera": "Driveway", "timestamp": "2026-12-28T08:05:00",
             "size": 100},
            {"id": 3, "camera": "Porch", "timestamp": "2026-12-28T08:10:00",
             "size": 100},
        ])
        self.store.enqueue("2")
        self.cache_clip("1")
        r = self.client.get("/api/recording/watchlist")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        by_camera = {row["camera"]: row for row in body["cameras"]}
        self.assertEqual(set(by_camera), {"Driveway", "Porch"})
        driveway = by_camera["Driveway"]
        self.assertEqual(driveway["cached"], 1)
        self.assertEqual(driveway["queued"], 1)
        self.assertEqual(driveway["indexed"], 0)  # clip 2 was queued
        # Auto-cache is on by default, so the flag is true even though
        # no Porch clip is cached yet.
        self.assertTrue(by_camera["Porch"]["auto_cached"])

    # -- cache ---------------------------------------------------------

    def test_cache_info_shows_usage_and_caps(self):
        self.store.merge_manifest([
            {"id": 1, "camera": "Driveway", "timestamp": "2026-12-28T08:00:00",
             "size": 100}])
        self.cache_clip("1", size=4096)
        r = self.client.get("/api/recording/cache")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["usage"]["clip_bytes"], 4096)
        self.assertEqual(body["usage"]["cached_clips"], 1)
        self.assertFalse(body["over_cap"])
        self.assertEqual(body["caps"]["max_gb"], 50)

    def test_cleanup_dry_run_then_real(self):
        from app.recording import cache as cache_mod
        cache_mod.GB = 1024
        self.addCleanup(setattr, cache_mod, "GB", 1024 ** 3)
        self.settings.update({"cache": {"max_gb": 1}})
        self.store.merge_manifest([
            {"id": 1, "camera": "Driveway", "timestamp": "2026-12-28T06:00:00",
             "size": 100}])
        self.cache_clip("1", size=4096)

        r = self.client.post("/api/recording/cache/cleanup",
                             json={"dry_run": True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["removed"], 1)
        self.assertTrue(os.path.exists(self.store.clip_path("1")))

        r = self.client.post("/api/recording/cache/cleanup", json={})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(os.path.exists(self.store.clip_path("1")))
        self.assertEqual(self.store.get("1")["state"], "indexed")

    # -- manual trigger --------------------------------------------------

    def test_run_triggers_a_pass(self):
        r = self.client.post("/api/recording/run", json={})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.scheduler.passes, [True])
        r = self.client.post("/api/recording/run", json={"refresh": False})
        self.assertEqual(self.scheduler.passes, [True, False])

    # -- wiring guards ---------------------------------------------------

    def test_clip_library_missing_gives_503(self):
        app = FastAPI()
        app.include_router(create_router(settings_store=self.settings,
                                         state=self.state))
        client = TestClient(app, raise_server_exceptions=False)
        self.assertEqual(client.get("/api/recording/watchlist").status_code, 503)


if __name__ == "__main__":
    unittest.main()