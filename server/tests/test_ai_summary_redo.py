"""Tests for the one-sentence clip summary and the redo-library job.

Run from the server folder:

    python3 -m unittest tests.test_ai_summary_redo -v

No AI server and no Blink: the tagging path runs in mock mode or with
the model call stubbed, and the data dirs are temporary.
"""

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from app.ai import backfill, service, store

from app.clips import services as clip_services
from app.clips import store as clips_store_mod


class SummaryPromptTests(unittest.TestCase):
    """build_prompt asks the model to improve the existing summary."""

    def test_no_summary_note_without_one(self):
        text = service.build_prompt({"name": "Front Door"},
                                    existing_tags=["person"],
                                    existing_summary="")
        self.assertNotIn("existing summary", text)

    def test_summary_note_when_refreshing(self):
        text = service.build_prompt({"name": "Front Door"},
                                    existing_summary="A car pulled in.")
        self.assertIn('The clip\'s existing summary is: "A car pulled in."',
                      text)
        self.assertIn("improve it", text)


class SummaryTagClipTests(unittest.TestCase):
    """tag_clip stores the summary; refresh hands the old one over."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai-summary-test-")
        os.environ["DATA_DIR"] = self.tmp
        store.DATA_DIR = self.tmp
        store.AI_DIR = os.path.join(self.tmp, "ai")
        store.SETTINGS_FILE = os.path.join(store.AI_DIR, "settings.json")
        store.REGISTRY_FILE = os.path.join(store.AI_DIR, "registry.json")
        os.environ["AI_MOCK"] = "1"
        self.addCleanup(lambda: os.environ.pop("AI_MOCK", None))
        os.makedirs(store.AI_DIR, exist_ok=True)
        os.makedirs(os.path.join(store.AI_DIR, "metadata"), exist_ok=True)
        self.clip_dir = os.path.join(self.tmp, "clips")
        os.makedirs(self.clip_dir, exist_ok=True)
        self.clip_path = os.path.join(self.clip_dir, "123.mp4")
        with open(self.clip_path, "wb") as f:
            f.write(b"stub")

    def tearDown(self):
        os.environ.pop("AI_MOCK", None)
        store.DATA_DIR = os.environ.get("DATA_DIR", "")
        shutil.rmtree(self.tmp, True)

    def _clip(self):
        return {"id": "123", "name": "Front Door", "path": self.clip_path}

    def test_mock_result_summary_is_stored(self):
        result = service.tag_clip(self._clip())
        self.assertTrue(result["summary"])
        meta_path = os.path.join(store.AI_DIR, "metadata", "123.json")
        with open(meta_path) as f:
            record = json.load(f)
        self.assertTrue(record["summary"])

    def test_openai_call_receives_existing_summary(self):
        os.environ.pop("AI_MOCK", None)
        store.update_settings({"mode": "openai",
                               "ai_server_url": "http://127.0.0.1:9999"})
        seen = {}

        def fake_openai(server_url, model_entry, clip, thumbnail_path,
                        settings, frame_mode="thumbnail", frames=None,
                        existing_tags=None, existing_summary=None):
            seen["existing_summary"] = existing_summary
            seen["existing_tags"] = existing_tags
            return json.dumps({"summary": "A better sentence.",
                               "tags": ["person"]})

        with mock.patch.object(service, "_call_openai", fake_openai):
            result = service.tag_clip(self._clip(), existing_summary="Old.",
                                      existing_tags=["person"])
        self.assertEqual(seen["existing_summary"], "Old.")
        self.assertEqual(seen["existing_tags"], ["person"])
        self.assertEqual(result["summary"], "A better sentence.")

    def test_plain_payload_carries_existing_summary(self):
        os.environ.pop("AI_MOCK", None)
        store.update_settings({"mode": "plain",
                               "ai_server_url": "http://127.0.0.1:9999"})
        captured = {}

        def fake_post(url, payload, api_key="", timeout=60):
            captured["payload"] = payload
            return 200, json.dumps({"summary": "x", "tags": ["person"]})

        with mock.patch.object(service, "_post_json", fake_post):
            service.tag_clip(self._clip(), existing_summary="Old line.")
        self.assertEqual(captured["payload"]["existing_summary"],
                         "Old line.")


class RedoBackfillTests(unittest.TestCase):
    """The redo job: re-download cached clips, tag everything fresh."""

    class FakeStore:
        def __init__(self, records):
            self.records = {str(r["id"]): dict(r) for r in records}
            self.enqueued = []
            self.forced = []

        def get(self, clip_id):
            rec = self.records.get(str(clip_id))
            return dict(rec) if rec else None

        def all_clips(self):
            return [dict(r) for r in self.records.values()]

        def enqueue(self, clip_id):
            self.enqueued.append(str(clip_id))
            rec = self.records.get(str(clip_id))
            if rec:
                rec["state"] = "queued"
                rec["cached"] = False

        def force_queue(self, clip_id):
            self.forced.append(str(clip_id))
            rec = self.records.get(str(clip_id))
            if rec:
                rec["state"] = "queued"
                rec["cached"] = False
                rec["size"] = None
                rec["duration"] = None
            return dict(rec) if rec else None

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai-redo-test-")
        os.environ["DATA_DIR"] = self.tmp
        store.DATA_DIR = self.tmp
        store.AI_DIR = os.path.join(self.tmp, "ai")
        store.SETTINGS_FILE = os.path.join(store.AI_DIR, "settings.json")
        store.REGISTRY_FILE = os.path.join(store.AI_DIR, "registry.json")
        os.environ["AI_MOCK"] = "1"
        os.makedirs(store.AI_DIR, exist_ok=True)
        os.makedirs(os.path.join(store.AI_DIR, "metadata"), exist_ok=True)
        self.addCleanup(lambda: os.environ.pop("AI_MOCK", None))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _wait(self, job, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = job.status()
            if not st["running"]:
                return st
            time.sleep(0.05)
        self.fail("job did not finish")

    def _records(self):
        return [{"id": "111", "cached": True, "state": "done",
                 "camera": "Front Door", "timestamp": None},
                {"id": "222", "cached": False, "state": "indexed",
                 "camera": "Porch", "timestamp": None}]

    def test_redo_mode_is_accepted(self):
        job = backfill.BackfillJob(self.FakeStore(self._records()),
                                   workers=2, mode="redo")
        self.assertEqual(job.mode, "redo")

    def test_redo_uses_the_copy_here_and_tags_fresh(self):
        seen = {}
        real_tag = service.tag_clip

        def spy(clip, thumbnail_path=None, force_mock=False,
                frame_mode=None, existing_tags=None, existing_summary=None,
                replace=False):
            self.assertTrue(replace)
            seen[clip["id"]] = (existing_tags, existing_summary)
            return real_tag(clip, thumbnail_path, force_mock, frame_mode)

        fake = self.FakeStore(self._records())
        fake.enqueue = lambda cid: (fake.enqueued.append(cid),
                                    fake.records[cid].update(cached=True, state="done"))
        job = backfill.BackfillJob(fake, workers=2, mode="redo")
        with mock.patch.object(service, "tag_clip", spy):
            st = job.start()
            st = self._wait(job)
        self.assertEqual(st["state"], "done")
        self.assertEqual(st["done"], 2)
        # only the clip that is not on this server is fetched
        self.assertEqual((fake.forced, fake.enqueued), ([], ["222"]))
        # nothing already on the clip is sent: both start from scratch
        self.assertEqual(seen["111"], (None, ""))
        self.assertEqual(seen["222"], (None, ""))

    def test_redo_does_not_requeue_a_clip_that_is_only_here(self):
        rec = dict(self._records()[0], in_manifest=False)
        fake = self.FakeStore([rec])
        job = backfill.BackfillJob(fake, workers=1, mode="redo")
        job.start()
        self.assertEqual(self._wait(job)["done"], 1)
        self.assertEqual((fake.forced, fake.enqueued), ([], []))

    def test_replace_takes_off_only_the_ai_tags(self):
        def apply(tags, **kw):
            return service._apply_ai_result({"id": "9"}, "s", tags, "m", "auto", **kw)
        apply(["rat", "hedgehog", "wind"])
        service.add_clip_tag("9", "ours")
        service.remove_clip_tag("9", "wind")
        rec = apply(["hedgehog", "wind"], replace=True)
        self.assertEqual(sorted(rec["tags"]), ["hedgehog", "ours"])
        self.assertEqual(rec["tag_origins"], {"hedgehog": "ai", "ours": "user"})

    def test_refresh_passes_existing_summary(self):
        seen = {}
        real_tag = service.tag_clip

        def spy(clip, thumbnail_path=None, force_mock=False,
                frame_mode=None, existing_tags=None, existing_summary=None):
            seen[clip["id"]] = existing_summary
            return real_tag(clip, thumbnail_path, force_mock, frame_mode)

        # a summary already stored for the cached clip
        meta = os.path.join(store.AI_DIR, "metadata", "111.json")
        with open(meta, "w") as f:
            json.dump({"clip_id": "111", "summary": "A hedgehog crossed.",
                       "tags": ["hedgehog"]}, f)

        # both clips cached: no download wait, straight to tagging
        records = [{"id": "111", "cached": True, "state": "done",
                    "camera": "Front Door", "timestamp": None},
                   {"id": "222", "cached": True, "state": "done",
                    "camera": "Porch", "timestamp": None}]
        fake = self.FakeStore(records)
        job = backfill.BackfillJob(fake, workers=2, mode="refresh")
        with mock.patch.object(service, "tag_clip", spy):
            job.start()
            self._wait(job)
        self.assertEqual(seen["111"], "A hedgehog crossed.")
        self.assertEqual(seen["222"], "")


class ClipStoreForceQueueTests(unittest.TestCase):
    """force_queue puts a downloaded clip back in the download queue."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="clips-fq-test-")
        self.store = clips_store_mod.ClipStore(
            os.path.join(self.tmp, "clips"),
            os.path.join(self.tmp, "index.json"))
        self.store.merge_manifest([{"id": "111", "camera": "Front Door",
                                    "timestamp": "2026-12-29T10:00:00",
                                    "size": 1000}])

    def tearDown(self):
        shutil.rmtree(self.tmp, True)

    def test_cached_clip_goes_back_to_queued(self):
        self.store.update("111", state="done", cached=True,
                          size=1000, duration=30)
        rec = self.store.force_queue("111")
        self.assertEqual(rec["state"], "queued")
        self.assertFalse(rec["cached"])
        self.assertIsNone(rec["size"])
        self.assertIsNone(rec["duration"])

    def test_in_flight_clip_is_left_alone(self):
        self.store.update("111", state="downloading", cached=True)
        rec = self.store.force_queue("111")
        self.assertEqual(rec["state"], "downloading")

    def test_unknown_id_raises(self):
        with self.assertRaises(KeyError):
            self.store.force_queue("999")


class SummaryListingTests(unittest.TestCase):
    """The listing carries ai_summary; tag counts feed the filter panel."""

    class FakeStore:
        def __init__(self, records):
            self.records = records

        def all_clips(self):
            return [dict(r) for r in self.records]

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="clips-sum-test-")
        patch = mock.patch("app.clips.settings.AI_METADATA_DIR", self.tmp)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _record(self, clip_id, rec):
        with open(os.path.join(self.tmp, clip_id + ".json"), "w") as f:
            json.dump(rec, f)

    def test_with_tags_adds_summary(self):
        self._record("c1", {"clip_id": "c1", "summary": "A hedgehog.",
                            "tags": ["hedgehog"]})
        out = clip_services._with_tags({"id": "c1", "tags": [],
                                        "timestamp": None})
        self.assertEqual(out["ai_summary"], "A hedgehog.")

    def test_no_summary_means_empty_string_not_placeholder(self):
        self._record("c2", {"clip_id": "c2", "tags": ["person"]})
        out = clip_services._with_tags({"id": "c2", "tags": [],
                                        "timestamp": None})
        self.assertEqual(out["ai_summary"], "")

    def test_all_tag_counts_counts_each_clip_once(self):
        self._record("c3", {"clip_id": "c3", "tags": ["Person", "cat"]})
        store = self.FakeStore([{"id": "c3", "tags": ["person"]},
                                {"id": "c4", "tags": ["cat"]}])
        counts = clip_services.all_tag_counts(store)
        # "Person" (AI) and "person" (index) on c3 are one tag, counted
        # once; "cat" is on both c3 and c4
        self.assertEqual(counts.get("person"), 1)
        self.assertEqual(counts.get("cat"), 2)


class RefreshEndpointTests(unittest.TestCase):
    """POST /api/ai/refresh/{clip_id}: one clip in refresh mode.

    The model call is stubbed; the endpoint must hand the clip's
    stored tags and summary to it, honour the frame mode, and hold a
    gate slot while it runs. No live server anywhere.
    """

    def setUp(self):
        # The made-up tagger, which counts as an AI only when asked for.
        asked = mock.patch.dict(os.environ, AI_MOCK="1")
        asked.start()
        self.addCleanup(asked.stop)
        # the router submodule, not the APIRouter the package exports
        # under the same name
        import importlib
        self.router_mod = importlib.import_module("app.ai.router")
        self.service = self.router_mod.service

    def _run(self, record, frame_mode=None):
        calls = []
        gate_calls = []

        def fake_tag(clip, thumbnail_path=None, force_mock=False,
                     frame_mode=None, existing_tags=None,
                     existing_summary=None):
            calls.append({"clip": clip,
                          "frame_mode": frame_mode,
                          "existing_tags": existing_tags,
                          "existing_summary": existing_summary})
            return {"ok": True, "tags": ["refreshed-tag"]}

        def fake_gated():
            import contextlib
            gate_calls.append(True)
            return contextlib.nullcontext()

        req = self.router_mod.TagRequest()
        if frame_mode is not None:
            req.frame_mode = frame_mode
        with mock.patch.object(self.service, "get_record",
                              return_value=record), \
             mock.patch.object(self.service, "tag_clip", fake_tag), \
             mock.patch.object(self.router_mod.gate, "gated", fake_gated):
            out = self.router_mod.refresh_clip("abc123", req)
        return out, calls, gate_calls

    def test_refresh_passes_existing_tags_and_summary(self):
        out, calls, gate_calls = self._run(
            {"tags": ["cat", "hedgehog"], "summary": "A cat walks past."})
        self.assertEqual(out["ok"], True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["existing_tags"], ["cat", "hedgehog"])
        self.assertEqual(calls[0]["existing_summary"], "A cat walks past.")
        self.assertEqual(calls[0]["clip"]["id"], "abc123")

    def test_refresh_without_a_record_starts_clean(self):
        _, calls, _ = self._run(None)
        self.assertEqual(calls[0]["existing_tags"], [])
        self.assertIsNone(calls[0]["existing_summary"])

    def test_refresh_blank_summary_is_none(self):
        _, calls, _ = self._run({"tags": [], "summary": "   "})
        self.assertIsNone(calls[0]["existing_summary"])

    def test_refresh_honours_frame_mode(self):
        _, calls, _ = self._run({"tags": [], "summary": None},
                                frame_mode="full_clip")
        self.assertEqual(calls[0]["frame_mode"], "full_clip")

    def test_refresh_holds_the_gate(self):
        _, _, gate_calls = self._run({"tags": [], "summary": None})
        self.assertEqual(len(gate_calls), 1)

    def test_refresh_tagging_error_is_502(self):
        def boom(*a, **k):
            raise self.service.TaggingError("server said no")

        with mock.patch.object(self.service, "get_record",
                              return_value={"tags": [], "summary": None}), \
             mock.patch.object(self.service, "tag_clip", boom):
            with self.assertRaises(Exception) as ctx:
                # a real req object: outside FastAPI the Body default
                # is not resolved
                self.router_mod.refresh_clip(
                    "abc123", self.router_mod.TagRequest())
        from fastapi import HTTPException
        self.assertIsInstance(ctx.exception, HTTPException)
        self.assertEqual(ctx.exception.status_code, 502)


if __name__ == "__main__":
    unittest.main()