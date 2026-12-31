"""New-clip auto-cache and auto-tag.

When the manifest refresh finds a new clip it is downloaded to the NAS
automatically (the recording scheduler, auto-cache default on), and
when the download finishes the worker hands the clip to the AI
auto-tag kick-off (ai/autotag.py): it tags the clip while the model is
free and keeps retrying while the server is busy, so new clips fill in
by themselves. The toggles are the Settings switches:
recording.auto_cache.enabled and ai settings auto_tag_new_clips, both
default on.
"""

import os
import shutil
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="autocache-test-"))
os.environ.setdefault("BLINK_EMAIL", "")
os.environ.setdefault("BLINK_PASSWORD", "")

from tests import APP_DIR
from app.ai import autotag, service
from app.ai import store as ai_store
from app.clips import downloader, index
from app.clips.store import ClipStore, STATE_DONE
from app.clips.worker import ClipWorker
from app.recording import settings_store as rec_settings


def _wait(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


class DefaultsTests(unittest.TestCase):
    def test_auto_cache_defaults_on(self):
        # New clips are cached (and then tagged) as
        # they arrive; the Settings toggle turns it off.
        self.assertTrue(rec_settings.DEFAULTS["auto_cache"]["enabled"])

    def test_auto_tag_new_clips_defaults_on(self):
        self.assertTrue(ai_store.DEFAULTS["auto_tag_new_clips"])


class WorkerHookTests(unittest.TestCase):
    """The worker calls on_downloaded once a clip is fully cached."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="worker-hook-")
        self.store = ClipStore(self.dir, os.path.join(self.dir, "index.json"))
        self.store.merge_manifest([{
            "id": "77", "camera": "Driveway", "event": "motion",
            "timestamp": "2026-12-29T18:00:00", "size": 2048,
        }])
        self.clip_id = "77"
        index._registry[self.clip_id] = types.SimpleNamespace(id=77)

        def fake_download(blink, item, dest_path, timeout=None):
            with open(dest_path, "wb") as f:
                f.write(b"fake mp4 bytes")
            return dest_path

        self._patch = mock.patch.object(downloader, "download_clip",
                                        fake_download)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        index._registry.pop(self.clip_id, None)
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_hook_fires_with_the_done_record(self):
        seen = []
        self.store.enqueue(self.clip_id)
        worker = ClipWorker(self.store, get_blink=lambda: object(),
                            poll_seconds=0.05, make_thumbnails=False,
                            on_downloaded=seen.append)
        worker.start()
        try:
            self.assertTrue(_wait(lambda: len(seen) == 1),
                            "on_downloaded was not called")
            rec = seen[0]
            self.assertEqual(rec["id"], self.clip_id)
            self.assertEqual(rec["state"], STATE_DONE)
            self.assertTrue(rec["cached"])
        finally:
            worker.stop()
            time.sleep(0.2)

    def test_a_broken_hook_does_not_fail_the_clip(self):
        def bad_hook(record):
            raise RuntimeError("hook blew up")

        self.store.enqueue(self.clip_id)
        worker = ClipWorker(self.store, get_blink=lambda: object(),
                            poll_seconds=0.05, make_thumbnails=False,
                            on_downloaded=bad_hook)
        worker.start()
        try:
            self.assertTrue(_wait(
                lambda: self.store.get(self.clip_id)["state"] == STATE_DONE),
                "clip never reached done")
            rec = self.store.get(self.clip_id)
            self.assertEqual(rec["state"], STATE_DONE)
        finally:
            worker.stop()
            time.sleep(0.2)


class AutotagTests(unittest.TestCase):
    """schedule() decides and runs the tagging on its own thread."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="autotag-")
        self.store = ClipStore(self.dir, os.path.join(self.dir, "index.json"))
        self.store.merge_manifest([{
            "id": "88", "camera": "Front Door", "event": "motion",
            "timestamp": "2026-12-29T19:00:00", "size": 4096,
        }])
        self.record = self.store.get("88")
        os.environ.pop("AI_MOCK", None)

    def tearDown(self):
        os.environ.pop("AI_MOCK", None)
        shutil.rmtree(self.dir, ignore_errors=True)
        autotag._inflight.clear()

    def test_toggle_off_does_nothing(self):
        with mock.patch.object(ai_store, "load_settings",
                               lambda: {"auto_tag_new_clips": False}), \
             mock.patch.object(service, "tag_clip") as tag:
            autotag.schedule(self.store, self.record)
            time.sleep(0.3)
            tag.assert_not_called()

    def test_no_ai_configured_skips_instead_of_writing_mock_tags(self):
        # effective mode is the mock dry-run and AI_MOCK is not set:
        # tagging would store made-up tags, so leave the clip alone.
        with mock.patch.object(service, "effective_mode",
                               lambda settings=None: "mock"), \
             mock.patch.object(service, "tag_clip") as tag:
            autotag.schedule(self.store, self.record)
            time.sleep(0.3)
            tag.assert_not_called()

    def test_tags_the_clip_when_ai_mock_is_on(self):
        os.environ["AI_MOCK"] = "1"
        with mock.patch.object(service, "get_record", lambda clip_id: None), \
             mock.patch.object(service, "tag_clip",
                               return_value={"tags": ["person"],
                                             "summary": "A person."}) as tag:
            autotag.schedule(self.store, self.record)
            self.assertTrue(_wait(lambda: tag.called),
                            "auto-tag did not run")
            clip = tag.call_args[0][0]
            self.assertEqual(clip["id"], "88")
            self.assertEqual(clip["camera"], "Front Door")

    def test_already_tagged_clips_are_left_alone(self):
        os.environ["AI_MOCK"] = "1"
        with mock.patch.object(service, "get_record",
                               lambda clip_id: {"tags": ["vehicle"]}), \
             mock.patch.object(service, "tag_clip") as tag:
            autotag.schedule(self.store, self.record)
            time.sleep(0.3)
            tag.assert_not_called()

    def test_a_second_schedule_while_one_runs_is_dropped(self):
        os.environ["AI_MOCK"] = "1"
        gate_open = threading.Event()

        def slow_tag(clip, **kw):
            gate_open.wait(5)
            return {"tags": ["person"]}

        with mock.patch.object(service, "get_record", lambda clip_id: None), \
             mock.patch.object(service, "tag_clip", side_effect=slow_tag) as tag:
            autotag.schedule(self.store, self.record)
            self.assertTrue(_wait(lambda: tag.called))
            autotag.schedule(self.store, self.record)  # same clip again
            time.sleep(0.2)
            self.assertEqual(tag.call_count, 1,
                             "the second schedule started a second attempt")
            gate_open.set()
            self.assertTrue(_wait(lambda: not autotag._inflight))

    def test_retryable_failures_keep_trying_then_succeed(self):
        os.environ["AI_MOCK"] = "1"
        calls = []

        def flaky(clip, **kw):
            calls.append(clip)
            if len(calls) < 3:
                raise service.BusyError("model busy")
            return {"tags": ["package"]}

        with mock.patch.object(service, "get_record", lambda clip_id: None), \
             mock.patch.object(service, "tag_clip", side_effect=flaky), \
             mock.patch.object(autotag, "RETRY_DELAYS_S", (0.01, 0.01, 0.01)):
            autotag.schedule(self.store, self.record)
            self.assertTrue(_wait(lambda: len(calls) >= 3),
                            "retrying stopped too early")
            self.assertTrue(_wait(lambda: not autotag._inflight))

    def test_permanent_failures_give_up_after_a_few_tries(self):
        os.environ["AI_MOCK"] = "1"
        calls = []

        def broken(clip, **kw):
            calls.append(clip)
            raise service.TaggingError("model returned nonsense")

        with mock.patch.object(service, "get_record", lambda clip_id: None), \
             mock.patch.object(service, "tag_clip", side_effect=broken), \
             mock.patch.object(autotag, "RETRY_DELAYS_S", (0.01,)):
            autotag.schedule(self.store, self.record)
            self.assertTrue(_wait(
                lambda: len(calls) >= autotag.MAX_PERMANENT_TRIES))
            time.sleep(0.2)
            self.assertLessEqual(len(calls), autotag.MAX_PERMANENT_TRIES)
            self.assertTrue(_wait(lambda: not autotag._inflight))


class WiringTests(unittest.TestCase):
    """The clips module wires the worker hook to the AI kick-off."""

    def test_clips_module_wires_the_hook(self):
        path = os.path.join(APP_DIR, "clips", "clips.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("on_downloaded=_auto_tag_hook", src)
        self.assertIn("autotag.schedule(store, record, on_tagged=alert)", src)

    def test_worker_calls_the_hook_after_done(self):
        path = os.path.join(APP_DIR, "clips", "worker.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("if self.on_downloaded is not None:", src)


if __name__ == "__main__":
    unittest.main()