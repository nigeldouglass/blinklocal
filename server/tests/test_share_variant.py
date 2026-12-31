"""The Messages-safe share variant.

iMessage would not send the Blink MP4 as-is, so every cached clip also
gets a <id>_share.mp4: H.264 high, yuv420p, AAC, +faststart. The
variant is made at sync time (the worker's pipeline), never at share
time; a Settings backfill pass makes the ones cached clips that lack
it; GET /api/clips/{id}/file?variant=share serves the variant, making
it on demand when it is missing, and falling back to the original if
that fails too. The original file is never touched.
"""

import os
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="share-variant-test-"))
os.environ.setdefault("BLINK_EMAIL", "")
os.environ.setdefault("BLINK_PASSWORD", "")

from tests import APP_DIR
from app.clips import sharejob, store as store_mod, transcode
from app.clips.store import ClipStore

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    HAS_FASTAPI = True
except ImportError:  # pragma: no cover
    HAS_FASTAPI = False


def _store(tmp):
    st = ClipStore(tmp, os.path.join(tmp, "index.json"))
    st.merge_manifest([{
        "id": "11", "camera": "Driveway", "event": "motion",
        "timestamp": "2026-12-29T18:58:04", "size": 4,
    }])
    return st


class TranscodeCommandTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="share-tx-")
        self.src = os.path.join(self.dir, "11.mp4")
        self.out = os.path.join(self.dir, "11_share.mp4")
        with open(self.src, "wb") as f:
            f.write(b"original bytes")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_command_arguments(self):
        captured = {}

        def side(cmd, **kw):
            captured["cmd"] = cmd
            captured["out"] = cmd[-1]
            with open(cmd[-1], "wb") as f:
                f.write(b"x" * 10)
            class R:
                returncode = 0
            return R()

        with mock.patch.object(transcode.subprocess, "run", side_effect=side):
            transcode.make_share_variant(self.src, self.out)
        cmd = captured["cmd"]
        joined = " ".join(cmd)
        self.assertIn("libx264", joined)
        self.assertIn("yuv420p", joined)
        self.assertIn("aac", joined)
        self.assertIn("+faststart", joined)
        self.assertIn(self.src, cmd)
        self.assertEqual(cmd[-1], self.out)

    def test_failure_removes_the_partial_file(self):
        import subprocess

        def side(cmd, **kw):
            with open(cmd[-1], "wb") as f:
                f.write(b"half")
            raise subprocess.CalledProcessError(1, cmd)

        with mock.patch.object(transcode.subprocess, "run", side_effect=side):
            with self.assertRaises(transcode.ShareError):
                transcode.make_share_variant(self.src, self.out)
        self.assertFalse(os.path.exists(self.out))

    def test_missing_source_raises(self):
        os.remove(self.src)
        with self.assertRaises(transcode.ShareError):
            transcode.make_share_variant(self.src, self.out)

    def test_names_must_be_the_clip_pair(self):
        bad = os.path.join(self.dir, "other.mp4")
        with open(bad, "wb") as f:
            f.write(b"x")
        with self.assertRaises(ValueError):
            transcode.make_share_variant(self.src, bad)
        with self.assertRaises(ValueError):
            transcode.make_share_variant(bad, self.out)


class SyncVariantTests(unittest.TestCase):
    """The worker makes the variant as part of the download pipeline."""

    def _worker_case(self, tmp, transcode_side):
        from app.clips import downloader, index
        from tests.clips.test_clips import FakeItem
        from app.clips.worker import ClipWorker

        st = _store(tmp)
        item = FakeItem("11", "Driveway")
        index.register_items([item])
        st.enqueue("11")
        # The download is faked: it just writes the clip file.
        def fake_download(blink, item_, dest):
            with open(dest, "wb") as f:
                f.write(b"clip bytes")

        def fake_share(src, out, timeout=transcode.TRANSCODE_TIMEOUT):
            transcode_side(out)

        with mock.patch.object(downloader, "download_clip", fake_download), \
             mock.patch.object(transcode, "make_share_variant", fake_share):
            worker = ClipWorker(st, get_blink=lambda: object(),
                                make_thumbnails=False)
            rec = worker.process_next()
        return st, rec

    def test_variant_made_at_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            def side(out):
                with open(out, "wb") as f:
                    f.write(b"shared")

            st, rec = self._worker_case(tmp, side)
            self.assertEqual(rec["state"], "done")
            self.assertTrue(rec["cached"])
            self.assertTrue(rec["share_cached"])
            self.assertTrue(os.path.exists(st.share_path("11")))

    def test_failed_variant_never_fails_the_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            def side(out):
                raise transcode.ShareError("ffmpeg broke")

            st, rec = self._worker_case(tmp, side)
            self.assertEqual(rec["state"], "done")
            self.assertTrue(rec["cached"])
            self.assertFalse(rec["share_cached"])


class ShareJobTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="share-job-")
        self.store = _store(self.dir)
        self.store.update("11", state=store_mod.STATE_DONE, cached=True)
        self.store.merge_manifest([{
            "id": "12", "camera": "Driveway", "event": "motion",
            "timestamp": "2026-12-29T19:00:00", "size": 4,
        }])
        self.store.update("12", state=store_mod.STATE_DONE, cached=True)
        sharejob.reset()

    def tearDown(self):
        sharejob.reset()
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def _wait(self, job, timeout=5):
        end = time.time() + timeout
        while job.is_running() and time.time() < end:
            time.sleep(0.02)

    def test_skips_clips_that_already_have_one(self):
        with open(self.store.share_path("11"), "wb") as f:
            f.write(b"already")
        made = []

        def fake_share(src, out, timeout=transcode.TRANSCODE_TIMEOUT):
            made.append(out)
            with open(out, "wb") as f:
                f.write(b"made")
            return 4

        with mock.patch.object(transcode, "make_share_variant", fake_share):
            job = sharejob.ShareVariantJob(self.store)
            job.start()
            self._wait(job)
            st = job.status()
        self.assertEqual(st["total"], 1)  # only clip 12
        self.assertEqual(st["state"], "done")
        self.assertEqual(st["done"], 1)
        self.assertEqual(len(made), 1)

    def test_all_present_is_a_no_op(self):
        for cid in ("11", "12"):
            with open(self.store.share_path(cid), "wb") as f:
                f.write(b"x")
        st = sharejob.ShareVariantJob(self.store).start()
        self.assertEqual(st, {"state": "idle", "total": 0, "done": 0,
                              "failed": 0, "left": 0, "failures": []})

    def test_failures_are_recorded_not_fatal(self):
        def fake_share(src, out, timeout=transcode.TRANSCODE_TIMEOUT):
            if out.endswith("12_share.mp4"):
                raise transcode.ShareError("ffmpeg broke")
            with open(out, "wb") as f:
                f.write(b"made")
            return 4

        with mock.patch.object(transcode, "make_share_variant", fake_share):
            job = sharejob.ShareVariantJob(self.store)
            job.start()
            self._wait(job)
            st = job.status()
        self.assertEqual(st["state"], "done")
        self.assertEqual(st["done"], 1)
        self.assertEqual(st["failed"], 1)
        self.assertEqual(st["failures"][0]["id"], "12")
        rec = self.store.get("12")
        self.assertFalse(rec["share_cached"])

    def test_one_job_at_a_time(self):
        def slow(src, out, timeout=transcode.TRANSCODE_TIMEOUT):
            time.sleep(0.3)
            with open(out, "wb") as f:
                f.write(b"made")
            return 4

        with mock.patch.object(transcode, "make_share_variant", slow):
            sharejob.start_backfill(self.store)
            try:
                with self.assertRaises(sharejob.ShareVariantJobError):
                    sharejob.start_backfill(self.store)
            finally:
                sharejob.stop_backfill()
                st = sharejob.status()
                end = time.time() + 3
                while st["state"] == "running" and time.time() < end:
                    time.sleep(0.02)
                    st = sharejob.status()

    def test_module_level_job_wiring(self):
        with mock.patch.object(transcode, "make_share_variant",
                               lambda src, out, timeout=10: 0):
            job = sharejob.start_backfill(self.store)
            self._wait(job)
            self.assertIn(sharejob.status()["state"], ("done", "stopped"))
            self.assertIn(sharejob.stop_backfill()["state"],
                          ("done", "stopped"))


@unittest.skipUnless(HAS_FASTAPI, "fastapi not installed")
class ShareFileEndpointTests(unittest.TestCase):
    def setUp(self):
        from app.clips.router import create_router

        self.dir = tempfile.mkdtemp(prefix="share-file-")
        self.store = _store(self.dir)
        self.store.update("11", state=store_mod.STATE_DONE, cached=True)
        with open(self.store.clip_path("11"), "wb") as f:
            f.write(b"original bytes")
        app = FastAPI()
        app.include_router(create_router())
        app.state.clip_store = self.store
        self.client = TestClient(app)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_without_variant_flag_serves_the_original(self):
        r = self.client.get("/api/clips/11/file")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"original bytes")

    def test_variant_flag_serves_the_existing_variant(self):
        with open(self.store.share_path("11"), "wb") as f:
            f.write(b"shared bytes")
        r = self.client.get("/api/clips/11/file?variant=share")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"shared bytes")

    def test_variant_made_on_demand_when_missing(self):
        def fake_share(src, out, timeout=transcode.TRANSCODE_TIMEOUT):
            with open(out, "wb") as f:
                f.write(b"made on demand")
            return 4

        with mock.patch.object(transcode, "make_share_variant", fake_share):
            r = self.client.get("/api/clips/11/file?variant=share")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"made on demand")
        self.assertTrue(self.store.get("11")["share_cached"])
        self.assertTrue(os.path.exists(self.store.share_path("11")))

    def test_on_demand_failure_falls_back_to_the_original(self):
        def boom(src, out, timeout=transcode.TRANSCODE_TIMEOUT):
            raise transcode.ShareError("ffmpeg broke")

        with mock.patch.object(transcode, "make_share_variant", boom):
            r = self.client.get("/api/clips/11/file?variant=share")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"original bytes")

    def test_the_filename_is_the_new_format_on_both(self):
        for url, expect in (("/api/clips/11/file", "Driveway_2026-12-29T18_58_04.mp4"),
                            ("/api/clips/11/file?variant=share", "Driveway_2026-12-29T18_58_04.mp4")):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertIn(expect, r.headers.get("content-disposition", ""))

    @unittest.skipUnless(HAS_FASTAPI, "fastapi not installed")
    def test_starting_the_job_requires_an_admin(self):
        r = self.client.post("/api/clips/share-variants")
        self.assertEqual(r.status_code, 401)

    def test_status_is_readable_without_an_admin(self):
        r = self.client.get("/api/clips/share-variants")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["state"], "idle")


class FrontendContractTests(unittest.TestCase):
    JS = os.path.join(APP_DIR, "static", "js")

    def _read(self, name):
        with open(os.path.join(self.JS, name), encoding="utf-8") as f:
            return f.read()

    def test_api_asks_for_the_share_variant(self):
        api = self._read("api.js")
        self.assertIn('variant=share', api)
        self.assertIn("clipShareFileUrl", api)
        # The prefetch and the share click both go through the variant.
        self.assertIn("API.clipShareFileUrl(id)", api)


if __name__ == "__main__":
    unittest.main()