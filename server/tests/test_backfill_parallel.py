"""Tests for the parallel backfill and the bounded tagging queue.

Run from the server folder:

    python3 -m unittest tests.test_backfill_parallel -v

Nothing here touches Blink, oMLX or the project's data/ folder: the
download worker is driven with a faked blinkpy item and faked ffmpeg,
the backfill is driven with a fake clip store whose downloads really
run in parallel, tagging is stubbed where the timing matters and left
real (mock mode) where the record written matters, and every clip index
and AI settings file lives in a temporary directory.

What is covered:

  * the download worker's thread pool: several clips at once when the
    concurrency is above 1, one at a time when it is 1, and no clip
    taken twice;
  * the store's claim_next() and reset_in_flight() (restart safety);
  * the tagging gate: never more than the limit at once, and the limit
    clamped to 1-4;
  * the backfill run itself: parallel, a failed clip does not stop the
    run, Stop respected, and a new run skipping what is already tagged;
  * the settings endpoint accepting and bounding tag_concurrency;
  * the refresh pass (every clip, existing tags sent on) and both passes
    following the frame setting.
"""

import contextlib
import datetime
import itertools
import json
import os
import shutil
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from app.account import register_account, sessions, settings_store
from app.account import store as account_store
from app.ai import backfill, gate, service
from app.ai import store as ai_store
from app.ai.backfill import BackfillJob
from app.ai.router import router as ai_router
from app.clips import downloader, index, store as clips_store, thumbnails
from app.clips import settings as clip_settings
from app.clips.worker import ClipWorker
from fastapi import FastAPI
from fastapi.testclient import TestClient

ADMIN_EMAIL = "admin@home.lan"
ADMIN_PASSWORD = "correct horse battery"


# ---------- fakes ----------

class FakeItem:
    """Stands in for blinkpy's LocalStorageMediaItem."""

    def __init__(self, clip_id, camera="Driveway", fail_download=False):
        self.id = clip_id
        self.name = camera
        self.created_at = datetime.datetime.now().replace(
            second=int(clip_id) % 60, microsecond=0)
        self.size = 36864
        self.size_bytes = 36864 * 1024
        self.fail_download = fail_download

    async def prepare_download(self, blink):
        return {"status": "success"}

    async def download_video(self, blink, file_name):
        if self.fail_download:
            return False
        with open(file_name, "wb") as f:
            f.write(b"\x00fake-mp4-bytes" * 10)
        return True


class FakeBlink:
    pass


def fake_run_factory(jpg_path):
    """ffprobe answers JSON, ffmpeg writes the thumbnail."""
    def run(cmd, **kwargs):
        if cmd[0] == thumbnails.settings.FFPROBE_BIN:
            out = ('{"format": {"duration": "42.0"}, "streams":'
                   ' [{"codec_type": "video", "width": 1920, "height":'
                   ' 1080, "duration": "42.0"}]}')
            return types.SimpleNamespace(stdout=out)
        if cmd[0] == thumbnails.settings.FFMPEG_BIN:
            with open(jpg_path, "wb") as f:
                f.write(b"\xff\xd8fake-jpeg")
            return types.SimpleNamespace(stdout="")
        raise AssertionError(f"unexpected command {cmd}")
    return run


class FakeDownload:
    """A downloader.download_clip stand-in that counts how many clips
    are being downloaded at the same time."""

    def __init__(self, delay=0.2, fail_ids=()):
        self.delay = delay
        self.fail_ids = {str(i) for i in fail_ids}
        self.lock = threading.Lock()
        self.in_flight = 0
        self.peak = 0
        self.ids = []

    def download_clip(self, blink, item, dest):
        clip_id = str(item.id)
        with self.lock:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
            self.ids.append(clip_id)
        try:
            time.sleep(self.delay)
            if clip_id in self.fail_ids:
                raise downloader.DownloadError(
                    f"simulated failure for {clip_id}")
            with open(dest, "wb") as f:
                f.write(b"\x00fake-mp4")
        finally:
            with self.lock:
                self.in_flight -= 1


class ParallelFakeStore:
    """A clip store whose download worker runs several clips at once,
    so a parallel backfill has something to be parallel with."""

    def __init__(self, clip_ids, clips_dir, fail_ids=()):
        self.clips_dir = clips_dir
        self.fail_ids = {str(i) for i in fail_ids}
        self.lock = threading.Lock()
        self.in_flight = 0
        self.peak_downloads = 0
        self.enqueued = []
        self.records = {}
        for i, clip_id in enumerate(clip_ids):
            self.records[str(clip_id)] = {
                "id": str(clip_id), "camera": "Porch", "in_manifest": True,
                "timestamp": f"2026-12-2{i % 9}T10:00:{i:02d}",
                "enqueued_at": f"2026-12-29T10:00:{i:02d}",
                "state": "indexed", "cached": False, "error": None,
            }
        self._stop = threading.Event()
        self._threads = [threading.Thread(target=self._loop, daemon=True)
                         for _ in range(3)]
        for t in self._threads:
            t.start()

    # --- the ClipStore interface the backfill uses ---

    def all_clips(self):
        return [dict(r) for r in self.records.values()]

    def get(self, clip_id):
        rec = self.records.get(str(clip_id))
        return dict(rec) if rec else None

    def enqueue(self, clip_id):
        with self.lock:
            rec = self.records.get(str(clip_id))
            if rec is None:
                return None
            self.enqueued.append(str(clip_id))
            if rec["state"] not in ("done", "downloading"):
                rec["state"] = "queued"
                rec["error"] = None
            return dict(rec)

    def reset_in_flight(self):
        with self.lock:
            reset = 0
            for rec in self.records.values():
                if rec["state"] == "downloading":
                    rec["state"] = "queued"
                    reset += 1
            return reset

    # --- the pretend download worker ---

    def _loop(self):
        while not self._stop.wait(0.02):
            with self.lock:
                queued = [r for r in self.records.values()
                          if r["state"] == "queued"]
                if not queued:
                    continue
                rec = queued[0]
                rec["state"] = "downloading"
            threading.Thread(target=self._download, args=(rec,),
                             daemon=True).start()

    def _download(self, rec):
        clip_id = rec["id"]
        with self.lock:
            self.in_flight += 1
            self.peak_downloads = max(self.peak_downloads, self.in_flight)
        try:
            time.sleep(0.05)
            if clip_id in self.fail_ids:
                rec["state"] = "failed"
                rec["error"] = "simulated download failure"
                return
            with open(os.path.join(self.clips_dir, clip_id + ".mp4"), "wb") as fh:
                fh.write(b"fake-clip")
            rec["state"] = "done"
            rec["cached"] = True
        finally:
            with self.lock:
                self.in_flight -= 1

    def stop(self):
        self._stop.set()
        for t in self._threads:
            t.join(timeout=2)


def state_counts(st):
    counts = {}
    for rec in st.all_clips():
        counts[rec.get("state")] = counts.get(rec.get("state"), 0) + 1
    return counts


class TempDataDir(unittest.TestCase):
    """Points the AI settings and metadata at a temp dir, and puts the
    module globals back afterwards."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="blink-parallel-test-")
        self._saved = (ai_store.DATA_DIR, ai_store.AI_DIR,
                       ai_store.SETTINGS_FILE, os.environ.get("DATA_DIR"))
        os.environ["DATA_DIR"] = self.tmp
        ai_store.DATA_DIR = self.tmp
        ai_store.AI_DIR = os.path.join(self.tmp, "ai")
        ai_store.SETTINGS_FILE = os.path.join(ai_store.AI_DIR, "settings.json")
        gate.reset()

    def tearDown(self):
        (ai_store.DATA_DIR, ai_store.AI_DIR, ai_store.SETTINGS_FILE,
         env) = self._saved
        gate.reset()
        if env is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = env
        shutil.rmtree(self.tmp, ignore_errors=True)


class WorkerConcurrencyTests(TempDataDir):
    """The download worker's thread pool."""

    def _store_with(self, clip_ids):
        tmp = self.tmp
        st = clips_store.ClipStore(os.path.join(tmp, "clips"),
                                   os.path.join(tmp, "index.json"))
        items = [FakeItem(i) for i in clip_ids]
        index.register_items(items)
        st.merge_manifest([index.record_from_item(i) for i in items])
        for i in clip_ids:
            st.enqueue(str(i))
        return st

    def _run_worker(self, st, download, concurrency, expect):
        jpg = st.thumb_path("1")
        with mock.patch("app.clips.worker.downloader.download_clip",
                        side_effect=download.download_clip), \
                mock.patch("subprocess.run",
                           side_effect=fake_run_factory(jpg)):
            worker = ClipWorker(st, get_blink=lambda: FakeBlink(),
                                poll_seconds=0.005, concurrency=concurrency)
            worker.start()
            deadline = time.time() + 20
            while time.time() < deadline:
                if state_counts(st).get("done", 0) >= expect:
                    break
                time.sleep(0.02)
            worker.stop(timeout=5)
        return worker

    def test_three_downloads_run_at_once(self):
        st = self._store_with([1, 2, 3])
        download = FakeDownload(delay=0.25)
        self._run_worker(st, download, 3, expect=3)
        self.assertEqual(state_counts(st).get("done"), 3)
        self.assertGreaterEqual(
            download.peak, 2,
            f"downloads should overlap at concurrency 3 (peak {download.peak})")

    def test_one_at_a_time_when_serial(self):
        st = self._store_with([1, 2, 3])
        download = FakeDownload(delay=0.15)
        self._run_worker(st, download, 1, expect=3)
        self.assertEqual(download.peak, 1, "concurrency 1 must stay serial")

    def test_every_clip_taken_once(self):
        st = self._store_with(list(range(1, 9)))
        download = FakeDownload(delay=0.05)
        self._run_worker(st, download, 4, expect=8)
        self.assertEqual(sorted(download.ids), [str(i) for i in range(1, 9)])

    def test_a_failed_clip_does_not_stop_the_others(self):
        st = self._store_with([1, 2, 3, 4])
        download = FakeDownload(delay=0.05, fail_ids=[2])
        self._run_worker(st, download, 2, expect=3)
        counts = state_counts(st)
        self.assertEqual(counts.get("done"), 3)
        self.assertEqual(counts.get("failed"), 1)
        self.assertIn("simulated failure", st.get("2")["error"])

    def test_stop_ends_the_worker(self):
        st = self._store_with([1])
        download = FakeDownload(delay=0.05)
        worker = self._run_worker(st, download, 2, expect=1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(worker.in_flight, 0)

    def test_concurrency_is_clamped_to_the_setting_range(self):
        st = self._store_with([1])
        self.assertEqual(
            ClipWorker(st, get_blink=lambda: FakeBlink(),
                       concurrency=99).concurrency,
            clip_settings.DOWNLOAD_CONCURRENCY_MAX)
        self.assertEqual(
            ClipWorker(st, get_blink=lambda: FakeBlink(),
                       concurrency=0).concurrency, 1)
        self.assertEqual(
            ClipWorker(st, get_blink=lambda: FakeBlink()).concurrency,
            clip_settings.download_concurrency())
        self.assertLessEqual(clip_settings.DOWNLOAD_CONCURRENCY_MAX, 4)

    def test_env_sets_the_default_concurrency(self):
        with mock.patch.dict(os.environ, {"CLIPS_DOWNLOAD_CONCURRENCY": "2"}):
            self.assertEqual(clip_settings.download_concurrency(), 2)
        with mock.patch.dict(os.environ, {"CLIPS_DOWNLOAD_CONCURRENCY": "9"}):
            self.assertEqual(clip_settings.download_concurrency(),
                             clip_settings.DOWNLOAD_CONCURRENCY_MAX)
        with mock.patch.dict(os.environ, {"CLIPS_DOWNLOAD_CONCURRENCY": "nonsense"}):
            self.assertEqual(clip_settings.download_concurrency(),
                             clip_settings.DOWNLOAD_CONCURRENCY_DEFAULT)


class StoreClaimTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="blink-claim-test-")
        self.st = clips_store.ClipStore(os.path.join(self.tmp, "clips"),
                                        os.path.join(self.tmp, "index.json"))
        # _now_iso only has whole seconds, so two clips queued in the
        # same second would tie; step the clock so the queue order is
        # unambiguous here.
        counter = itertools.count()

        def stepping_now():
            n = next(counter)
            return "2026-01-01T%02d:%02d:%02d" % (n // 3600,
                                                  (n // 60) % 60, n % 60)

        patcher = mock.patch.object(clips_store, "_now_iso",
                                    side_effect=stepping_now)
        patcher.start()
        self.addCleanup(patcher.stop)
        for i in (3, 1, 2):                  # deliberately out of order
            self.st.merge_manifest([index.record_from_item(FakeItem(i))])
        self.st.enqueue("1")                 # queued first, so oldest
        self.st.enqueue("3")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_claim_takes_the_oldest_and_marks_it_downloading(self):
        first = self.st.claim_next()
        self.assertEqual(first["id"], "1")
        self.assertEqual(first["state"], "downloading")
        self.assertIsNotNone(first.get("started_at"))
        second = self.st.claim_next()
        self.assertEqual(second["id"], "3", "clip 1 must not come back")
        self.assertIsNone(self.st.claim_next())

    def test_claim_on_an_empty_queue(self):
        st = clips_store.ClipStore(os.path.join(self.tmp, "clips2"),
                                   os.path.join(self.tmp, "index2.json"))
        self.assertIsNone(st.claim_next())

    def test_reset_in_flight_puts_interrupted_clips_back(self):
        self.st.claim_next()
        self.assertEqual(self.st.get("1")["state"], "downloading")
        self.st.update("3", state="done", cached=True)
        self.assertEqual(self.st.reset_in_flight(), 1)
        self.assertEqual(self.st.get("1")["state"], "queued")
        # a clip that finished is left alone, and a second reset finds
        # nothing to do
        self.assertEqual(self.st.get("3")["state"], "done")
        self.assertEqual(self.st.reset_in_flight(), 0)

    def test_concurrent_claims_never_repeat(self):
        for i in range(2, 9):
            self.st.merge_manifest([index.record_from_item(FakeItem(i))])
            self.st.enqueue(str(i))
        claimed = []
        lock = threading.Lock()

        def claim_loop():
            while True:
                rec = self.st.claim_next()
                if rec is None:
                    return
                with lock:
                    claimed.append(rec["id"])

        threads = [threading.Thread(target=claim_loop) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(len(claimed), 8)
        self.assertEqual(len(set(claimed)), 8, f"claims repeated: {claimed}")


class GateTests(TempDataDir):
    def test_never_more_than_the_limit_at_once(self):
        ai_store.update_settings({"tag_concurrency": 2})
        gate.reset()
        self.assertEqual(gate.configured_limit(), 2)
        live = 0
        peak = 0
        lock = threading.Lock()

        def holder():
            nonlocal live, peak
            with gate.gated():
                with lock:
                    live += 1
                    peak = max(peak, live)
                time.sleep(0.05)
                with lock:
                    live -= 1

        threads = [threading.Thread(target=holder) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        self.assertLessEqual(peak, 2, "the gate let too many through")
        self.assertEqual(peak, 2, "the gate should be using its slots")

    def test_every_caller_gets_through(self):
        ai_store.update_settings({"tag_concurrency": 1})
        gate.reset()
        calls = []
        lock = threading.Lock()

        def one():
            with gate.gated():
                with lock:
                    calls.append(1)

        threads = [threading.Thread(target=one) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        self.assertEqual(len(calls), 5)

    def test_a_failed_call_releases_its_slot(self):
        ai_store.update_settings({"tag_concurrency": 1})
        gate.reset()
        with self.assertRaises(RuntimeError):
            with gate.gated():
                raise RuntimeError("tagging failed")
        self.assertEqual(gate.status()["in_use"], 0)
        with gate.gated():                 # would hang if held
            pass

    def test_status_reports_the_limit_and_use(self):
        ai_store.update_settings({"tag_concurrency": 1})
        gate.reset()
        gate._slot()
        self.assertEqual(gate.status()["limit"], 1)
        with gate.gated():
            self.assertEqual(gate.status()["in_use"], 1)
        self.assertEqual(gate.status()["in_use"], 0)

    def test_env_overrides_the_setting(self):
        ai_store.update_settings({"tag_concurrency": 1})
        with mock.patch.dict(os.environ, {"AI_TAG_CONCURRENCY": "3"}):
            gate.reset()
            self.assertEqual(gate.configured_limit(), 3)

    def test_limit_is_clamped(self):
        ai_store.update_settings({"tag_concurrency": 3})
        with mock.patch.dict(os.environ, {"AI_TAG_CONCURRENCY": "99"}):
            gate.reset()
            self.assertEqual(gate.configured_limit(),
                             ai_store.TAG_CONCURRENCY_MAX)
        ai_store.update_settings({"tag_concurrency": 2})
        gate.reset()
        self.assertEqual(gate.configured_limit(), 2)

    def test_default_is_two(self):
        gate.reset()
        self.assertEqual(gate.configured_limit(),
                         ai_store.TAG_CONCURRENCY_DEFAULT)
        self.assertEqual(ai_store.TAG_CONCURRENCY_DEFAULT, 2)


class BackfillParallelTests(TempDataDir):
    def setUp(self):
        super().setUp()
        ai_store.update_settings({"mode": "mock", "frame_mode": "thumbnail",
                                  "tag_concurrency": 2})

    def _job(self, clip_ids, workers=3, **kwargs):
        st = ParallelFakeStore(clip_ids, self.tmp, **kwargs)
        self.addCleanup(st.stop)
        return BackfillJob(st, workers=workers), st

    def _wait(self, job, timeout=40):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not job.status()["running"]:
                return job.status()
            time.sleep(0.05)
        self.fail("backfill did not finish in time")

    def test_runs_several_clips_at_once(self):
        job, st = self._job(list(range(1, 7)), workers=3)
        with mock.patch.object(service, "tag_clip",
                               return_value={"tags": ["motion"]}) as tag:
            job.start()
            status = self._wait(job)
        self.assertEqual(status["done"], 6, status)
        self.assertEqual(status["failed"], 0)
        self.assertEqual(tag.call_count, 6)
        self.assertGreaterEqual(
            st.peak_downloads, 2,
            f"the backfill should queue clips in parallel (peak "
            f"{st.peak_downloads})")

    def test_workers_default_to_the_download_concurrency(self):
        with mock.patch.object(clip_settings, "download_concurrency",
                               return_value=3):
            st = ParallelFakeStore([1], self.tmp)
            self.addCleanup(st.stop)
            job = BackfillJob(st)
        self.assertEqual(job.workers, 3)

    def test_workers_is_clamped(self):
        st = ParallelFakeStore([1], self.tmp)
        self.addCleanup(st.stop)
        self.assertEqual(BackfillJob(st, workers=99).workers, 4)
        self.assertIn(BackfillJob(st, workers="x").workers, range(1, 5))

    def test_tagging_never_exceeds_the_gate_limit(self):
        # Tagging is the slow part here, so the gate is what stops the
        # model being asked for all of them at once.
        job, st = self._job(list(range(1, 9)), workers=4)
        live = 0
        peak_tag = 0
        lock = threading.Lock()

        def slow_tag(clip, **kwargs):
            nonlocal live, peak_tag
            with lock:
                live += 1
                peak_tag = max(peak_tag, live)
            time.sleep(0.08)
            with lock:
                live -= 1
            return {"tags": ["motion"]}

        with mock.patch.object(service, "tag_clip", side_effect=slow_tag):
            job.start()
            status = self._wait(job)
        self.assertEqual(status["done"], 8, status)
        self.assertLessEqual(peak_tag, 2,
                             f"{peak_tag} tags were in flight at once")
        self.assertEqual(peak_tag, 2)

    def test_a_failed_clip_is_requeued_and_does_not_stop_the_run(self):
        job, st = self._job(list(range(1, 5)), workers=2, fail_ids=[2, 4])
        with mock.patch.object(service, "tag_clip",
                               return_value={"tags": []}):
            job.start()
            deadline = time.time() + 40
            status = job.status()
            while time.time() < deadline and not (
                    status["done"] == 2 and status["will_retry"] == 2):
                time.sleep(0.05)
                status = job.status()
            self.assertTrue(
                status["done"] == 2 and status["will_retry"] == 2,
                f"the failed clips were never requeued: {status}")
            # The failed clips are back on the queue, not dropped: the
            # run stays alive retrying them while the others carry on.
            self.assertEqual(status["failed"], 0, status)
            self.assertEqual(status["retrying"], ["2", "4"])
            job.stop()
            status = self._wait(job, timeout=20)
        self.assertFalse(status["running"])
        self.assertEqual(status["will_retry"], 0)
        self.assertEqual(status["failed"], 0)
        self.assertEqual(status["done"], 2)

    def test_stopping_leaves_the_rest_untagged(self):
        job, st = self._job(list(range(1, 13)), workers=2)

        def slow_tag(clip, **kwargs):
            time.sleep(0.15)
            return {"tags": ["motion"]}

        with mock.patch.object(service, "tag_clip", side_effect=slow_tag):
            job.start()
            time.sleep(1.5)
            job.stop()
            status = self._wait(job, timeout=20)
        self.assertFalse(status["running"])
        self.assertGreaterEqual(status["done"], 1)
        self.assertLess(status["done"] + status["failed"], status["total"],
                        "a stopped run should not have tagged everything")

    def test_a_new_run_skips_the_tagged_clips(self):
        # What a restart mid-backfill looks like: the tagged clips are
        # not in the target list, and the clips left mid-download go
        # back in the queue and are tried again.
        st = ParallelFakeStore(list(range(1, 5)), self.tmp)
        self.addCleanup(st.stop)
        with mock.patch.object(service, "tag_clip", return_value={"tags": []}):
            job = BackfillJob(st, workers=2)
            job.start()
            first = self._wait(job)
        self.assertEqual(first["done"], 4)

        # pretend two clips were interrupted while downloading and
        # never got tagged: exactly what a restart leaves behind
        for clip_id in ("1", "2"):
            rec = st.records[clip_id]
            rec["state"] = "downloading"
            rec["cached"] = False
        self.assertEqual(st.reset_in_flight(), 2)

        # clips 3 and 4 got their tags; 1 and 2 were interrupted
        with mock.patch.object(
                service, "get_record",
                side_effect=lambda clip_id: {"tags": ["motion"]}
                if str(clip_id) in ("3", "4") else None):
            again = BackfillJob(st, workers=2)
            self.assertEqual(sorted(r["id"] for r in again._targets()),
                             ["1", "2"],
                             "the interrupted clips should be retried")

    def test_tagged_clips_are_not_targets(self):
        st = ParallelFakeStore([1, 2], self.tmp)
        self.addCleanup(st.stop)
        with mock.patch.object(
                service, "get_record",
                side_effect=lambda clip_id: {"tags": ["motion"]}
                if str(clip_id) == "1" else None):
            self.assertEqual([r["id"] for r in BackfillJob(st)._targets()],
                             ["2"])


    def test_a_run_can_keep_to_chosen_clips(self):
        st = ParallelFakeStore([1, 2, 3], self.tmp)
        self.addCleanup(st.stop)
        job = BackfillJob(st, mode="redo", only=["3", "1", "gone"])
        self.assertEqual(sorted(r["id"] for r in job._targets()), ["1", "3"])
        self.assertTrue(job.status()["chosen"])
        self.assertFalse(BackfillJob(st, mode="redo").status()["chosen"])
        self.assertEqual(BackfillJob(st, only=[])._targets(), [])

    def test_the_address_passes_the_chosen_clips_on(self):
        import importlib
        router = importlib.import_module("app.ai.router")
        with mock.patch.dict(os.environ, AI_MOCK="1"), \
                mock.patch.object(router.backfill, "start_backfill") as start:
            router.backfill_start(router.BackfillRequest(
                mode="refresh", ids=["7"], clip_store=object()), _admin={})
        self.assertEqual(start.call_args.kwargs["only"], ["7"])
        with self.assertRaises(ValueError):
            router.BackfillRequest(ids=[])


class SettingsEndpointTests(TempDataDir):
    """The settings and backfill endpoints: the tag limit, and the two
    passes. Accounts live in the temp dir like the rest of this file."""

    def setUp(self):
        super().setUp()
        # The made-up tagger, which counts as an AI only when asked for.
        asked = mock.patch.dict(os.environ, AI_MOCK="1")
        asked.start()
        self.addCleanup(asked.stop)

    def _client(self):
        settings_store._cache.update({"mtime": None, "settings": None})
        ai_store.ensure_dirs()
        app = FastAPI()
        register_account(app)
        app.include_router(ai_router)
        admin = account_store.create_user(ADMIN_EMAIL, ADMIN_PASSWORD,
                                         role="admin")
        client = TestClient(app)
        client.cookies.set(sessions.COOKIE_NAME,
                           sessions.create_session(admin["id"], 30))
        return client

    def tearDown(self):
        backfill._job = None
        super().tearDown()

    def test_tag_concurrency_can_be_set(self):
        client = self._client()
        ok = client.put("/api/ai/settings", json={"tag_concurrency": 3})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["tag_concurrency"], 3)
        settings = client.get("/api/ai/settings").json()
        self.assertEqual(settings["tag_concurrency"], 3)
        self.assertEqual(settings["tag_gate"]["limit"], 3)

    def test_tag_concurrency_is_bounded(self):
        client = self._client()
        for bad in (0, 5, -1, "two", None):
            res = client.put("/api/ai/settings", json={"tag_concurrency": bad})
            self.assertEqual(res.status_code, 400, f"{bad}: {res.text}")

    def test_tag_endpoint_still_tags(self):
        client = self._client()
        res = client.post("/api/ai/tag/4242",
                          json={"camera": "Porch", "force_mock": True})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["tags"])


# ---------- refresh pass and frame mode ----------

class RefreshTests(TempDataDir):
    """Mode "refresh": every clip, with the tags it already carries."""

    def wait(self, job, timeout=25):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not job.status()["running"]:
                return job.status()
            time.sleep(0.05)
        self.fail("the job did not finish in time")

    def _prior_record(self, tags=("person", "vehicle"), pending="package"):
        record = {"tags": list(tags), "summary": "A person at the door",
                  "suggestions": []}
        if pending:
            record["suggestions"].append({"tag": pending,
                                          "status": "pending"})
        return record

    def test_refresh_covers_tagged_clips_too(self):
        st = ParallelFakeStore([1, 2, 3, 4], self.tmp)
        self.addCleanup(st.stop)
        prior = self._prior_record()
        with mock.patch.object(service, "get_record", return_value=prior):
            refresh = [r["id"] for r in BackfillJob(st, mode="refresh")._targets()]
            backfill = [r["id"] for r in BackfillJob(st, mode="backfill")._targets()]
        self.assertEqual(refresh, ["1", "2", "3", "4"],
                         "refresh works through every clip")
        self.assertEqual(backfill, [],
                         "a backfill still skips the clips that have tags")

    def test_refresh_sends_the_tags_already_on_the_clip(self):
        st = ParallelFakeStore([1, 2], self.tmp)
        self.addCleanup(st.stop)
        seen = {}

        def tag(clip, thumbnail_path=None, force_mock=False,
                frame_mode=None, existing_tags=None, existing_summary=None):
            seen[clip["id"]] = existing_tags
            return {"tags": ["person"], "summary": "s"}

        with mock.patch.object(service, "get_record",
                               return_value=self._prior_record()), \
                mock.patch.object(service, "tag_clip", side_effect=tag):
            job = BackfillJob(st, workers=2, mode="refresh")
            job.start()
            status = self.wait(job)

        self.assertEqual(status["mode"], "refresh", status)
        self.assertEqual(status["done"], 2, status["failures"])
        self.assertEqual(sorted(seen["1"]), ["package", "person", "vehicle"],
                         "applied tags and pending suggestions both go on")

    def test_a_backfill_pass_sends_no_existing_tags(self):
        # An untagged clip is the backfill's target, so it has no tags
        # to hand over: the model is asked from the frames alone.
        st = ParallelFakeStore([1], self.tmp)
        self.addCleanup(st.stop)
        seen = {}

        def tag(clip, thumbnail_path=None, force_mock=False,
                frame_mode=None, existing_tags=None, existing_summary=None):
            seen["sent"] = existing_tags
            return {"tags": ["person"], "summary": "s"}

        with mock.patch.object(service, "tag_clip", side_effect=tag):
            job = BackfillJob(st, workers=1)
            job.start()
            status = self.wait(job)

        self.assertEqual(status["mode"], "backfill")
        self.assertIsNone(seen["sent"],
                          "a first-time tag carries no stale tag list")

    def test_an_unknown_mode_falls_back_to_backfill(self):
        st = ParallelFakeStore([1], self.tmp)
        self.addCleanup(st.stop)
        self.assertEqual(BackfillJob(st, mode="something else").mode,
                         "backfill")

    def test_the_prompt_names_the_tags_already_on_the_clip(self):
        prompt = service.build_prompt({"id": "c", "camera": "Driveway"},
                                      existing_tags=["person", "package"])
        self.assertIn("Tags already recorded for this clip: person, package",
                      prompt)
        self.assertIn("add any that are missing", prompt)
        plain = service.build_prompt({"id": "c", "camera": "Driveway"})
        self.assertNotIn("Tags already recorded", plain,
                         "a fresh tag asks the same question as before")


class RefreshEndpointTests(SettingsEndpointTests):
    def test_refresh_pass_can_be_started_and_stopped(self):
        client = self._client()
        res = client.post("/api/ai/backfill", json={"mode": "refresh"})
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(res.json()["mode"], "refresh")
        # Nothing is indexed in this temp dir, so the pass is over by the
        # time we ask it to stop: a 409 here means it had finished.
        stop = client.post("/api/ai/backfill/stop", json={})
        self.assertIn(stop.status_code, (200, 201, 409), stop.text)

    def test_an_unknown_mode_is_refused(self):
        client = self._client()
        res = client.post("/api/ai/backfill", json={"mode": "re-tag-everything"})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("mode", res.json()["detail"])

    def test_no_mode_means_backfill(self):
        client = self._client()
        res = client.post("/api/ai/backfill", json={})
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(res.json()["mode"], "backfill")
        client.post("/api/ai/backfill/stop", json={})


class PhaseCountTests(TempDataDir):
    """The four progress rows: downloads, thumbnails, tagging, summary.

    Each row counts only the clips that have genuinely finished that
    phase, so the rows sit at different numbers while a run is going:
    the download row leads, the tagging row follows, and the summary row
    can stay behind the tagging one when the model returns tags with no
    sentence.
    """

    def setUp(self):
        super().setUp()
        ai_store.update_settings({"ai_server_url": "http://127.0.0.1:8000",
                                  "mode": "plain"})

    def tearDown(self):
        backfill._job = None
        super().tearDown()

    def wait(self, job, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not job.status()["running"]:
                return job.status()
            time.sleep(0.05)
        self.fail("the job did not finish in time")

    def wait_for(self, job, condition, timeout=20):
        """Poll the job's status until condition(status) holds."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = job.status()
            if condition(status):
                return status
            time.sleep(0.05)
        self.fail(f"the job never reached {condition(job.status())}")

    def _store(self, clip_ids):
        st = ParallelFakeStore(clip_ids, os.path.join(self.tmp, "clips"))
        st.clips_dir = os.path.join(self.tmp, "clips")
        os.makedirs(st.clips_dir, exist_ok=True)
        self.addCleanup(st.stop)
        return st

    def _write_still(self, st, rec):
        """Stand in for the thumbnail the download worker makes."""
        if rec["state"] == "done":
            rec["thumbnail_cached"] = True
            with open(os.path.join(st.clips_dir, rec["id"] + ".jpg"),
                      "wb") as fh:
                fh.write(b"jpeg")

    def _run(self, clip_ids, thumbnails=True, summary="A person at the "
             "door", fail_ids=(), mode="backfill", workers=3,
             tagger=None, cached=False, frame_mode=None, wait=True):
        """Run the job over clips whose downloads write the files the
        phases look for, with the model call stubbed by `tagger`.

        frame_mode="full_clip" also stubs the frame sampling, so the
        records come back with frames_sampled the way a real full-clip
        run writes it."""
        st = self._store(clip_ids)
        st.fail_ids = set(str(i) for i in fail_ids)
        if cached:
            # Everything is already on disk before the run starts.
            for rec in st.records.values():
                rec["state"] = "done"
                rec["cached"] = True
                rec["thumbnail_cached"] = thumbnails
                with open(os.path.join(st.clips_dir,
                                       rec["id"] + ".mp4"), "wb") as fh:
                    fh.write(b"cached")
                if thumbnails:
                    with open(os.path.join(st.clips_dir,
                                           rec["id"] + ".jpg"), "wb") as fh:
                        fh.write(b"jpeg")
        elif thumbnails:
            original = st._download

            def download(rec):
                original(rec)
                self._write_still(st, rec)
            st._download = download

        def call(server_url, model_entry, clip, thumbnail_path, settings,
                 fm="thumbnail", frames=None, existing_tags=None,
                 existing_summary=None):
            if tagger is not None:
                tagger()
            return json.dumps({"summary": summary, "tags": ["person"]})

        patches = [
            mock.patch.object(service, "_call_plain", side_effect=call),
            mock.patch.object(service, "CLIPS_DIR", st.clips_dir),
        ]
        if frame_mode == "full_clip":
            ai_store.update_settings({"frame_mode": "full_clip"})
            patches.append(mock.patch.object(
                service, "sample_frame_times",
                side_effect=lambda clip_path, duration, max_frames=None:
                    [0.5 * i for i in range(5)]))
            patches.append(mock.patch.object(
                service, "extract_frame_images",
                side_effect=lambda clip_path, times:
                    [(t, "data:image/jpeg;base64,F%s" % t)
                     for t in times]))
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for patch in patches:
            stack.enter_context(patch)
        job = BackfillJob(st, workers=workers, mode=mode)
        job.start()
        if not wait:
            # Leave the job running with the patches in place until the
            # test's cleanup: the test drives it from here.
            return job, st, None
        status = self.wait(job)
        stack.close()
        return job, st, status

    def test_every_row_counts_when_the_run_finishes(self):
        job, st, status = self._run([1, 2, 3])
        self.assertEqual(status["done"], 3, status["failures"])
        self.assertEqual(
            status["phases"], {"downloaded": 3, "frames": 0, "tagged": 3})

    def test_the_download_row_leads_the_tagging_row(self):
        """While the model is answering, the download row is already
        ahead and the frames and tags rows are still at zero."""
        release = threading.Event()
        in_tagger = threading.Event()

        def tagger():
            in_tagger.set()
            release.wait(20)

        st = self._store([1, 2, 3, 4])
        original = st._download

        def download(rec):
            original(rec)
            self._write_still(st, rec)
        st._download = download

        def call(server_url, model_entry, clip, thumbnail_path, settings,
                 fm="thumbnail", frames=None, existing_tags=None,
                 existing_summary=None):
            tagger()
            return json.dumps({"summary": "A person at the door",
                               "tags": ["person"]})

        with mock.patch.object(service, "_call_plain", side_effect=call), \
                mock.patch.object(service, "CLIPS_DIR", st.clips_dir):
            job = BackfillJob(st, workers=3)
            job.start()
            try:
                # The three clips in flight are downloaded and have their
                # stills while the model is still answering the first.
                self.wait_for(job, lambda s: s["phases"]["downloaded"] >= 3)
                self.assertTrue(in_tagger.wait(10),
                                "the model call never started")
                mid = job.status()
                self.assertEqual(mid["phases"]["tagged"], 0, mid)
                self.assertEqual(mid["phases"]["frames"], 0, mid)
                self.assertGreater(mid["phases"]["downloaded"],
                                   mid["done"], mid)
            finally:
                release.set()
            status = self.wait(job)
        self.assertEqual(
            status["phases"], {"downloaded": 4, "frames": 0, "tagged": 4})

    def test_the_frames_row_counts_when_clips_are_tagged_from_frames(self):
        # Full-clip tagging records how many frames it sampled, so the
        # Frames row moves with the Tags row.
        job, st, status = self._run([1, 2, 3], frame_mode="full_clip")
        self.assertEqual(
            status["phases"], {"downloaded": 3, "frames": 3, "tagged": 3})

    def test_tags_count_without_a_sentence(self):
        # A record is tagged whatever the summary says; with no sentence
        # to show the Tags row still counts it.
        job, st, status = self._run([1, 2, 3], summary="")
        self.assertEqual(status["phases"]["tagged"], 3)
        self.assertEqual(status["phases"]["downloaded"], 3)

    def test_cached_clips_count_on_the_download_row_without_a_download(self):
        """A clip already on the disk counts for that row at once: the
        run does not wait for a download that has already happened."""
        job, st, status = self._run([1, 2, 3], cached=True)
        self.assertEqual(
            status["phases"], {"downloaded": 3, "frames": 0, "tagged": 3})

    def test_a_failed_download_is_requeued_not_dropped(self):
        """A clip whose download fails goes back on the retry queue and
        the run stays alive with it: nothing is dropped while the job
        runs. Stop clears the queue and the clip stays untagged."""
        job, st, _ = self._run([1, 2, 3], fail_ids=[2], wait=False)
        try:
            deadline = time.time() + 30
            status = job.status()
            while time.time() < deadline and not (
                    status["done"] == 2 and status["will_retry"] == 1):
                time.sleep(0.05)
                status = job.status()
            self.assertEqual(status["done"], 2)
            self.assertEqual(status["failed"], 0,
                             "a failed download is retried, not dropped")
            self.assertEqual(status["retrying"], ["2"])
            self.assertEqual(
                status["phases"], {"downloaded": 2, "frames": 0,
                                   "tagged": 2})
            job.stop()
            status = self.wait(job)
            self.assertFalse(status["running"])
            self.assertEqual(status["will_retry"], 0)
            self.assertEqual(status["failed"], 0)
            self.assertEqual(status["done"], 2)
        finally:
            if job._thread and job._thread.is_alive():
                job.stop()

    def test_the_refresh_pass_counts_its_phases_too(self):
        job, st, status = self._run([1, 2], mode="refresh")
        self.assertEqual(status["mode"], "refresh")
        self.assertEqual(status["total"], 2)
        self.assertEqual(
            status["phases"], {"downloaded": 2, "frames": 0, "tagged": 2})

    def test_the_redo_pass_counts_its_phases_too(self):
        job, st, status = self._run([1, 2], mode="redo", cached=True)
        self.assertEqual(status["mode"], "redo")
        self.assertEqual(
            status["phases"], {"downloaded": 2, "frames": 0, "tagged": 2})

    def test_status_reports_the_phases_and_the_labels(self):
        job, st, status = self._run([1])
        self.assertEqual(sorted(status["phases"]),
                         ["downloaded", "frames", "tagged"])
        self.assertEqual(status["phase_labels"]["downloaded"], "Downloading")
        self.assertEqual(status["phase_labels"]["frames"], "Frames")
        self.assertEqual(status["phase_labels"]["tagged"],
                         "Tags and summary")

    def test_the_endpoint_reports_the_three_rows(self):
        client = self._client()
        idle = client.get("/api/ai/backfill").json()
        self.assertEqual(sorted(idle["phases"]),
                         ["downloaded", "frames", "tagged"])
        self.assertEqual(idle["phase_labels"]["frames"], "Frames")

    def _client(self):
        settings_store._cache.update({"mtime": None, "settings": None})
        ai_store.ensure_dirs()
        app = FastAPI()
        register_account(app)
        app.include_router(ai_router)
        admin = account_store.create_user(ADMIN_EMAIL, ADMIN_PASSWORD,
                                         role="admin")
        client = TestClient(app)
        client.cookies.set(sessions.COOKIE_NAME,
                           sessions.create_session(admin["id"], 30))
        return client


class FrameModeTests(TempDataDir):
    """Both passes sample frames the way the frame setting says."""

    def setUp(self):
        super().setUp()
        ai_store.update_settings({"ai_server_url": "http://127.0.0.1:8000",
                                  "mode": "plain"})

    def _payloads(self, mode, frame_mode, n_frames=5):
        st = ParallelFakeStore([1], self.tmp)
        self.addCleanup(st.stop)
        payloads = []
        sampled = []

        def call(server_url, model_entry, clip, thumbnail_path, settings,
                 fm="thumbnail", frames=None, existing_tags=None,
                 existing_summary=None):
            payloads.append({"frame_mode": fm,
                             "frames": [url for _t, url in (frames or [])],
                             "thumbnail": bool(thumbnail_path),
                             "existing_tags": existing_tags})
            return json.dumps({"summary": "A person at the door",
                               "tags": ["person"]})

        def fake_sample(clip_path, duration, max_frames=None):
            sampled.append(clip_path)
            return [0.5 * i for i in range(n_frames)]

        def fake_extract(clip_path, times):
            return [(t, f"data:image/jpeg;base64,F{t}") for t in times]

        ai_store.update_settings({"frame_mode": frame_mode})
        with mock.patch.object(service, "_call_plain", side_effect=call), \
                mock.patch.object(service, "sample_frame_times",
                                  side_effect=fake_sample), \
                mock.patch.object(service, "extract_frame_images",
                                  side_effect=fake_extract), \
                mock.patch.object(service, "CLIPS_DIR", st.clips_dir):
            job = BackfillJob(st, workers=1, mode=mode)
            job.start()
            status = self.wait(job)
        self.assertEqual(status["failed"], 0, status["failures"])
        self.assertEqual(len(payloads), 1, payloads)
        return payloads[0], sampled

    def wait(self, job, timeout=25):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not job.status()["running"]:
                return job.status()
            time.sleep(0.05)
        self.fail("the job did not finish in time")

    def test_thumbnail_mode_sends_one_still_and_no_samples(self):
        payload, sampled = self._payloads("backfill", "thumbnail")
        self.assertEqual(payload["frame_mode"], "thumbnail")
        self.assertEqual(payload["frames"], [],
                         "thumbnail mode samples no extra frames")
        self.assertEqual(sampled, [], "no frames are extracted")

    def test_full_clip_mode_samples_frames_across_the_clip(self):
        payload, sampled = self._payloads("backfill", "full_clip")
        self.assertEqual(payload["frame_mode"], "full_clip")
        self.assertEqual(len(payload["frames"]), 5,
                         "the job sends the sampled frames to the model")
        self.assertEqual(len(sampled), 1,
                         "frames are sampled from the cached clip once")
        self.assertTrue(sampled[0].endswith("1.mp4"), sampled[0])

    def test_refresh_also_follows_the_frame_setting(self):
        payload, sampled = self._payloads("refresh", "full_clip",
                                          n_frames=4)
        self.assertEqual(payload["frame_mode"], "full_clip")
        self.assertEqual(len(payload["frames"]), 4)
        self.assertEqual(len(sampled), 1)


class RetryQueueTests(TempDataDir):
    """Failed clips are not dropped: they go back on a retry queue and
    are tried again while the job runs, backing off progressively, so
    the job only ends when every clip is tagged or finally failed.
    Failures worth retrying (busy 409, timeout, connection, download)
    never count against the cap; failures that are the model's own hit
    the cap and are then finally recorded. Stop halts everything,
    retries included, and the queue is persisted with the job state so
    a restart does not lose the clips."""

    def setUp(self):
        super().setUp()
        # A real server mode, so the model call goes through
        # _call_plain (the default "auto" with no server configured
        # falls back to mock, which never calls it).
        ai_store.update_settings({"ai_server_url": "http://127.0.0.1:8000",
                                  "mode": "plain"})
        # Keep the backoff short so the tests run fast; the shape of
        # the schedule is what matters.
        patcher = mock.patch.object(
            backfill, "RETRY_BACKOFF_S", (0.05, 0.1, 0.15, 0.2))
        patcher.start()
        self.addCleanup(patcher.stop)
        # The in-call 409 retries are tested in test_open_tags; here a
        # busy error should reach the retry queue on the first failure,
        # so the inner retry stands down.
        patcher = mock.patch.object(service, "BUSY_RETRY_DELAYS_S", ())
        patcher.start()
        self.addCleanup(patcher.stop)

    def _store(self, clip_ids):
        st = ParallelFakeStore(clip_ids, os.path.join(self.tmp, "clips"))
        os.makedirs(st.clips_dir, exist_ok=True)
        for rec in st.records.values():
            rec["state"] = "done"
            rec["cached"] = True
            rec["thumbnail_cached"] = True
            with open(os.path.join(st.clips_dir, rec["id"] + ".mp4"), "wb") as fh:
                fh.write(b"cached")
            with open(os.path.join(st.clips_dir, rec["id"] + ".jpg"), "wb") as fh:
                fh.write(b"jpeg")
        self.addCleanup(st.stop)
        return st

    def _job(self, st, call):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(
            service, "_call_plain", side_effect=call))
        stack.enter_context(mock.patch.object(
            service, "CLIPS_DIR", st.clips_dir))
        job = BackfillJob(st, workers=1)
        self.addCleanup(lambda: job.stop()
                        if job._thread and job._thread.is_alive() else None)
        return job

    def _wait(self, job, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = job.status()
            if not status["running"]:
                return status
            time.sleep(0.05)
        if job._thread and job._thread.is_alive():
            job.stop()
        self.fail(f"job still running after {timeout}s: {job.status()}")

    def _wait_for(self, job, condition, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = job.status()
            if condition(status):
                return status
            time.sleep(0.05)
        if job._thread and job._thread.is_alive():
            job.stop()
        self.fail(f"condition not met within {timeout}s: {job.status()}")

    def test_a_transient_failure_is_requeued_and_retried(self):
        st = self._store([1])
        calls = []

        def call(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise service.BusyError(
                    "AI server returned 409: model 'm' is busy")
            return json.dumps({"summary": "A cat", "tags": ["cat"]})

        job = self._job(st, call)
        job.start()
        status = self._wait(job)
        self.assertEqual(status["done"], 1)
        self.assertEqual(status["failed"], 0)
        self.assertEqual(status["will_retry"], 0)
        self.assertEqual(len(calls), 2, "the clip should be tried again")

    def test_failed_clips_back_off_progressively(self):
        st = self._store([1])
        job = BackfillJob(st, workers=1)
        # The schedule grows 30 s, 1 min, 2 min, then caps at 5 min;
        # patched here to short values. Transient failures never count
        # as poison failures.
        expected = (0.05, 0.1, 0.15, 0.2, 0.2)
        for tries_before, wait_s in zip(range(5), expected):
            queue = []
            entry = {"rec": {"id": "1"}, "tries": tries_before, "perm": 0,
                     "not_before": 0.0}
            before = time.time()
            job._settle(("failed", service.BusyError("busy")), entry, queue)
            after = time.time()
            self.assertEqual(queue, [entry], "the clip goes back on the queue")
            self.assertEqual(entry["tries"], tries_before + 1)
            self.assertEqual(entry["perm"], 0)
            self.assertGreaterEqual(entry["not_before"], before + wait_s * 0.9)
            self.assertLessEqual(entry["not_before"], after + wait_s + 1.0)

    def test_a_poison_clip_is_finally_failed_after_the_cap(self):
        st = self._store([1])
        calls = []

        def call(*args, **kwargs):
            calls.append(1)
            raise service.TaggingError(
                "Invalid JSON in AI response: Expecting value: line 1 column 1")

        with mock.patch.object(backfill, "RETRY_MAX_ATTEMPTS", 3):
            job = self._job(st, call)
            job.start()
            status = self._wait(job)
        self.assertEqual(status["done"], 0)
        self.assertEqual(status["failed"], 1)
        self.assertEqual(status["will_retry"], 0)
        self.assertEqual(len(calls), 3, "the cap stops the retries")
        self.assertEqual(len(status["failures"]), 1)
        self.assertIn("1: Invalid JSON", status["failures"][0])

    def test_transient_failures_do_not_count_toward_the_cap(self):
        st = self._store([1])
        calls = []

        def call(*args, **kwargs):
            calls.append(1)
            if len(calls) <= 5:
                if len(calls) == 3:
                    raise service.RetryableTaggingError(
                        "Could not reach AI server at http://x: refused")
                raise service.BusyError("409: model 'm' is busy")
            return json.dumps({"summary": "A cat", "tags": ["cat"]})

        with mock.patch.object(backfill, "RETRY_MAX_ATTEMPTS", 3):
            job = self._job(st, call)
            job.start()
            status = self._wait(job, timeout=60)
        self.assertEqual(status["done"], 1)
        self.assertEqual(status["failed"], 0,
                         "transient failures never hit the cap")
        self.assertEqual(len(calls), 6)

    def test_stop_halts_pending_retries(self):
        st = self._store([1])

        def call(*args, **kwargs):
            raise service.BusyError("409: model 'm' is busy")

        with mock.patch.object(backfill, "RETRY_BACKOFF_S", (60,)):
            job = self._job(st, call)
            job.start()
            self._wait_for(job, lambda s: s["will_retry"] >= 1)
            # The queued clip is persisted with the job state.
            with open(backfill._retry_state_path()) as fh:
                saved = json.load(fh)
            self.assertEqual([e["rec"]["id"] for e in saved], ["1"])
            job.stop()
            status = self._wait(job)
            self.assertEqual(status["state"], "done")
            self.assertEqual(status["will_retry"], 0)
            self.assertEqual(status["failed"], 0)
            self.assertEqual(status["done"], 0)
            with open(backfill._retry_state_path()) as fh:
                self.assertEqual(json.load(fh), [],
                                 "Stop clears the persisted retries too")

    def test_the_retry_queue_is_saved_and_loaded(self):
        st = self._store([1])
        job = BackfillJob(st, workers=1)
        job._save_retry_queue([{"rec": {"id": "1", "camera": "Front Door"},
                                "tries": 3, "perm": 1,
                                "not_before": time.time() + 30}])
        loaded = job._load_retry_queue()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["rec"]["id"], "1")
        self.assertEqual(loaded[0]["tries"], 3)
        self.assertEqual(loaded[0]["perm"], 1)

    def test_queued_clips_tagged_in_the_meantime_are_dropped(self):
        st = self._store([1])
        job = BackfillJob(st, workers=1)
        job._save_retry_queue([{"rec": {"id": "1"}, "tries": 1, "perm": 0,
                                "not_before": 0}])
        meta = os.path.join(ai_store.AI_DIR, "metadata", "1.json")
        os.makedirs(os.path.dirname(meta), exist_ok=True)
        with open(meta, "w") as fh:
            json.dump({"tags": ["person"], "summary": "A person"}, fh)
        self.assertEqual(job._load_retry_queue(), [])

    def test_the_cap_counts_attempts_from_earlier_runs(self):
        """A clip that already failed twice before a restart only gets
        two more attempts before the cap records it as failed."""
        st = self._store([1])
        seeder = BackfillJob(st, workers=1)
        seeder._save_retry_queue([{"rec": {"id": "1"}, "tries": 2, "perm": 2,
                                   "not_before": time.time() - 5}])
        calls = []

        def call(*args, **kwargs):
            calls.append(1)
            raise service.TaggingError("Invalid JSON in AI response: x")

        with mock.patch.object(backfill, "RETRY_MAX_ATTEMPTS", 4):
            job = self._job(st, call)
            job.start()
            status = self._wait(job)
        self.assertEqual(status["failed"], 1)
        self.assertEqual(status["done"], 0)
        self.assertEqual(len(calls), 2,
                         "the earlier attempts count toward the cap")
        self.assertIn("Invalid JSON", status["failures"][0])


if __name__ == "__main__":
    unittest.main()
