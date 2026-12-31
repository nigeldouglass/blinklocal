"""Regression: the AI backfill's download queue must reach the worker.

29 Dec 2026: main.py mounted the AI router without calling
set_clip_store(), so the backfill fell back to FileClipIndex and wrote
"queued" straight into clips_index.json. The running ClipStore (and
the download worker) keeps everything in memory, never saw the queue,
and the 5-minute re-index overwrote the file: every backfill clip
timed out after 5 minutes without downloading. Three guards here:

1. main.py's lifespan hands register_clips()' store to
   ai_router.set_clip_store (contract check on the source);
2. a clip queued by a real BackfillJob is downloaded by a real
   ClipWorker talking to the same live store (end to end);
3. the 5-minute manifest re-index merges instead of overwriting: a
   queued clip keeps its state and enqueued_at through a refresh.
"""

import os
import shutil
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from tests import APP_DIR
from app.clips import downloader, index
from app.clips.store import ClipStore, STATE_QUEUED, STATE_DONE
from app.clips.worker import ClipWorker
from app.ai import backfill, service

MAIN_PY = os.path.join(APP_DIR, "main.py")


class MainWiringTests(unittest.TestCase):
    def test_main_hands_the_live_store_to_the_ai_router(self):
        with open(MAIN_PY, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("clip_store = register_clips(app)", src)
        self.assertIn("ai_set_clip_store(clip_store)", src)


class ReindexKeepsQueueStateTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="blink-backfill-wiring-")
        self.store = ClipStore(self.dir, os.path.join(self.dir, "idx.json"))
        self.manifest = [{
            "id": "9000000001", "camera": "Porch", "event": "Motion",
            "timestamp": "2026-12-29T10:00:00+00:00", "size": 12345,
        }]
        self.store.merge_manifest(self.manifest)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_queued_clip_survives_a_manifest_refresh(self):
        self.store.enqueue("9000000001")
        queued = self.store.get("9000000001")
        # The every-5-minutes refresh, on the same store: the record
        # keeps its queued state and enqueue time.
        self.store.merge_manifest(self.manifest)
        after = self.store.get("9000000001")
        self.assertEqual(after["state"], STATE_QUEUED)
        self.assertEqual(after["enqueued_at"], queued["enqueued_at"])
        self.assertIsNotNone(self.store.next_queued())


class BackfillReachesWorkerTests(unittest.TestCase):
    """End to end on the live store: backfill queues, the worker
    downloads, the backfill sees it cached and tags it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="blink-backfill-e2e-")
        self.store = ClipStore(self.dir, os.path.join(self.dir, "idx.json"))
        self.clip_id = "9000000002"
        self.store.merge_manifest([{
            "id": self.clip_id, "camera": "Porch", "event": "Motion",
            "timestamp": "2026-12-29T10:00:00+00:00", "size": 12345,
        }])
        # the manifest registry the worker looks the item up in
        index._registry[self.clip_id] = types.SimpleNamespace(id=int(self.clip_id))
        # a download that writes the mp4 instead of talking to Blink
        def fake_download(blink, item, dest_path, timeout=None):
            with open(dest_path, "wb") as f:
                f.write(b"fake mp4 bytes")
            return dest_path
        self._patches = [
            mock.patch.object(downloader, "download_clip", fake_download),
            # the AI service: no tags yet, tagging is recorded not run
            mock.patch.object(service, "get_record", lambda clip_id: None),
            mock.patch.object(service, "tag_clip",
                              side_effect=lambda rec, **kw: {"tags": ["motion"]}),
            # fast polling and a generous-enough but short wait
            mock.patch.object(backfill, "POLL_SECONDS", 0.05),
            mock.patch.object(backfill, "CLIP_WAIT_SECONDS", 10),
        ]
        for p in self._patches:
            p.start()
        self.worker = ClipWorker(self.store, get_blink=lambda: object(),
                                 poll_seconds=0.05, make_thumbnails=False)
        self.worker.start()

    def tearDown(self):
        job = backfill._job
        if job is not None:
            try:
                job.stop()
            except backfill.BackfillError:
                pass  # already finished
        self.worker.stop()
        # no join(): ClipWorker._stop shadows Thread's internal method,
        # so Thread.join raises; the daemon thread exits on its own.
        time.sleep(0.2)
        index._registry.pop(self.clip_id, None)
        for p in reversed(self._patches):
            p.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_backfill_clip_is_queued_and_downloaded_by_the_worker(self):
        job = backfill.start_backfill(self.store)
        deadline = time.time() + 15
        st = job.status()
        while st["running"] and time.time() < deadline:
            time.sleep(0.1)
            st = job.status()
        self.assertFalse(st["running"], "backfill did not finish in time")
        self.assertEqual(st["done"], 1, f"failures: {st['failures']}")
        self.assertEqual(st["failed"], 0)
        self.assertEqual(st["left"], 0)
        # the clip is on disk, marked done in the live store...
        self.assertTrue(os.path.exists(self.store.clip_path(self.clip_id)))
        rec = self.store.get(self.clip_id)
        self.assertEqual(rec["state"], STATE_DONE)
        self.assertTrue(rec["cached"])
        # ...and the queue is drained.
        self.assertIsNone(self.store.next_queued())


if __name__ == "__main__":
    unittest.main()