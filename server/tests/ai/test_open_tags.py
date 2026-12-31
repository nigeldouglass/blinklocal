"""Open vocabulary and tag origins.

Run from the server folder:

    python3 -m unittest tests.ai.test_open_tags -v

The tagger starts from the configured vocabulary but may add a tag it
thinks genuinely fits; those new tags are applied to the clip and
appended to the stored vocabulary. Every applied tag records its origin
("ai" or "user") so the UI can draw AI tags dashed and user tags solid.
No AI server, no Blink, no network: tagging runs in mock mode and the
data lives in a temporary DATA_DIR.
"""

import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import register_account, sessions
from app.account import store as account_store
from app.ai import service, store
from app.ai.router import router as ai_router

USER_EMAIL = "user@example.com"
USER_PASSWORD = "user-pass-123"


def sign_in(client, email=USER_EMAIL, password=USER_PASSWORD, role="user"):
    try:
        user = account_store.create_user(email, password, role=role)
    except ValueError:
        user = account_store.get_user_by_email(email)
    token = sessions.create_session(user["id"], 30)
    client.cookies.set(sessions.COOKIE_NAME, token)
    return user


class TmpDataTestCase(unittest.TestCase):
    """Temp DATA_DIR wired into the AI store and the tagging service."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai-open-tags-test-")
        os.environ["DATA_DIR"] = self.tmp
        store.DATA_DIR = self.tmp
        store.AI_DIR = os.path.join(self.tmp, "ai")
        store.SETTINGS_FILE = os.path.join(store.AI_DIR, "settings.json")
        store.API_KEYS_FILE = os.path.join(store.AI_DIR, "api_keys.env")
        store.ensure_dirs()
        service.CLIPS_DIR = os.path.join(self.tmp, "clips")
        os.makedirs(service.CLIPS_DIR, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class PromptAndParseTests(TmpDataTestCase):
    def test_prompt_allows_conservative_new_tags(self):
        prompt = service.build_prompt({"id": "1", "camera": "Front Door"})
        self.assertIn("person", prompt)               # the vocabulary is listed
        self.assertIn("not in the vocabulary", prompt)
        self.assertIn("conservative", prompt)

    def test_prompt_forbids_motion_tags(self):
        # Every clip is motion-triggered, so "motion"
        # says nothing and must never come back
        prompt = service.build_prompt({"id": "1", "camera": "Front Door"})
        self.assertIn("motion-triggered", prompt)
        refresh = service.build_prompt({"id": "1", "camera": "Front Door"},
                                       existing_tags=["motion", "person"])
        self.assertIn("motion-triggered", refresh)

    def test_parse_drops_motion_tags(self):
        # the prompt rule has braces: the parser drops them whatever the
        # model answers
        summary, tags = service.parse_ai_response(
            '{"summary": "s", "tags": ["motion", "Movement", "person"]}',
            ["person"])
        self.assertEqual(tags, ["person"])

    def test_mock_result_has_no_motion(self):
        used, (_summary, tags) = service._mock_result(
            {"id": "1", "camera": "Front Door"})
        self.assertNotIn("motion", tags)
        self.assertIn("person", tags)

    def test_parse_keeps_tags_outside_the_vocabulary(self):
        summary, tags = service.parse_ai_response(
            '{"summary": "A hedgehog", "tags": ["person", "hedgehog", '
            '"person"]}', ["person"])
        self.assertEqual(summary, "A hedgehog")
        self.assertEqual(tags, ["person", "hedgehog"])   # de-duplicated, not filtered

    def test_parse_still_raises_on_garbage(self):
        with self.assertRaises(service.TaggingError):
            service.parse_ai_response("no json here", ["person"])


class MalformedJsonTests(unittest.TestCase):
    """The oMLX model sometimes returns JSON the model forgot to finish or
    wrapped in things the old parser choked on ("Invalid JSON ... line 4 column 1")."""

    def test_fenced_json(self):
        summary, tags = service.parse_ai_response(
            '```json\n{"summary": "A cat", "tags": ["cat"]}\n```')
        self.assertEqual((summary, tags), ("A cat", ["cat"]))

    def test_prose_before_and_after(self):
        summary, tags = service.parse_ai_response(
            'Sure, here is the description:\n'
            '{"summary": "A cat", "tags": ["cat"]}\n'
            'Hope that helps!')
        self.assertEqual((summary, tags), ("A cat", ["cat"]))

    def test_prose_with_braces_after_json(self):
        # the old greedy {.*} match swallowed the commentary too, which is
        # how "line 4 column 1" errors got into the backfill log
        summary, tags = service.parse_ai_response(
            '{"summary": "A cat", "tags": ["cat"]}\n'
            'Note: {the cat} is on the patio.')
        self.assertEqual((summary, tags), ("A cat", ["cat"]))

    def test_trailing_comma(self):
        summary, tags = service.parse_ai_response(
            '{"summary": "A cat", "tags": ["cat",]}')
        self.assertEqual((summary, tags), ("A cat", ["cat"]))

    def test_truncated_tail(self):
        # the answer stopped mid-array: the tags found before the cut
        # survive
        summary, tags = service.parse_ai_response(
            '{"summary": "A cat", "tags": ["cat", "rat"')
        self.assertEqual((summary, tags), ("A cat", ["cat", "rat"]))

    def test_truncated_inside_string(self):
        summary, tags = service.parse_ai_response(
            '{"summary": "A cat walk')
        self.assertEqual(summary, "A cat walk")
        self.assertEqual(tags, [])

    def test_unrepairable_still_raises(self):
        with self.assertRaises(service.TaggingError):
            service.parse_ai_response('{summary: cat}')


class JsonRetryTests(TmpDataTestCase):
    """tag_clip() retries the model call once when the JSON is unusable,
    inside the same gate slot the caller holds (the gate wraps tag_clip,
    not the single HTTP call)."""

    def setUp(self):
        super().setUp()
        store.update_settings({"mode": "plain",
                               "ai_server_url": "http://127.0.0.1:8000"})

    def test_good_json_is_not_retried(self):
        good = json.dumps({"summary": "A cat", "tags": ["cat"]})
        with mock.patch.object(service, "_call_plain",
                               side_effect=[good]) as call:
            record = service.tag_clip({"id": "999", "camera": "Front Door"})
        self.assertEqual(call.call_count, 1)
        self.assertEqual(record["summary"], "A cat")

    def test_bad_json_retries_once_and_succeeds(self):
        good = json.dumps({"summary": "A cat", "tags": ["cat"]})
        with mock.patch.object(service, "_call_plain",
                               side_effect=["rubbish", good]) as call:
            record = service.tag_clip({"id": "999", "camera": "Front Door"})
        self.assertEqual(call.call_count, 2)
        self.assertEqual(record["summary"], "A cat")
        self.assertEqual(record["tags"], ["cat"])

    def test_bad_json_twice_fails_the_clip(self):
        with mock.patch.object(service, "_call_plain",
                               side_effect=["rubbish",
                                            "{summary: cat}"]) as call:
            with self.assertRaises(service.TaggingError) as ctx:
                service.tag_clip({"id": "999", "camera": "Front Door"})
        self.assertEqual(call.call_count, 2)
        self.assertIn("Invalid JSON", str(ctx.exception))


class BusyRetryTests(TmpDataTestCase):
    """omlx answers 409 while the model is unloading: a transient
    refusal, retried with backoff inside the same gate slot before the
    clip is failed. A genuine 409 conflict is not
    retried."""

    BUSY = ('{"error":{"message":"Model \'m\' is busy; cannot start work '
            'while unload is pending until active requests finish or are '
            'aborted","type":"invalid_request_error"}}')

    @staticmethod
    def _envelope(content):
        # the OpenAI-style answer shape _call_openai unpacks
        return json.dumps({"choices": [{"message": {"content": content}}]})

    GOOD = _envelope(json.dumps({"summary": "A cat", "tags": ["cat"]}))

    def setUp(self):
        super().setUp()
        store.update_settings({"mode": "openai",
                               "ai_server_url": "http://127.0.0.1:8000"})

    def test_busy_409_retries_then_succeeds(self):
        with mock.patch.object(service, "_post_json",
                               side_effect=[(409, self.BUSY),
                                            (200, self.GOOD)]) as post, \
                mock.patch.object(service.time, "sleep") as sleep:
            record = service.tag_clip({"id": "1", "camera": "Front Door"})
        self.assertEqual(post.call_count, 2)
        self.assertEqual(record["summary"], "A cat")
        self.assertEqual(record["tags"], ["cat"])
        sleep.assert_called_once_with(5)        # first backoff delay

    def test_busy_409_exhaustion_keeps_the_original_text(self):
        with mock.patch.object(service, "_post_json",
                               side_effect=[(409, self.BUSY)] * 4) as post, \
                mock.patch.object(service.time, "sleep") as sleep:
            with self.assertRaises(service.BusyError) as ctx:
                service.tag_clip({"id": "1", "camera": "Front Door"})
        self.assertEqual(post.call_count, 4)    # first call + 3 retries
        self.assertEqual([c.args[0] for c in sleep.call_args_list],
                         list(service.BUSY_RETRY_DELAYS_S))
        msg = str(ctx.exception)                # the server's own words
        self.assertIn("AI server returned 409", msg)
        self.assertIn("is busy", msg)

    def test_genuine_409_conflict_is_not_retried(self):
        with mock.patch.object(service, "_post_json",
                               side_effect=[(409, "conflict: already "
                                          "tagged")]) as post, \
                mock.patch.object(service.time, "sleep") as sleep:
            with self.assertRaises(service.TaggingError) as ctx:
                service.tag_clip({"id": "1", "camera": "Front Door"})
        self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()
        self.assertNotIsInstance(ctx.exception, service.BusyError)

    def test_busy_409_on_the_json_retry_also_retried(self):
        # first answer unusable, then the server goes busy on the retry:
        # the busy wait applies to that attempt too
        with mock.patch.object(service, "_post_json",
                               side_effect=[(200, BusyRetryTests._envelope("rubbish")),
                                            (409, self.BUSY),
                                            (200, self.GOOD)]) as post, \
                mock.patch.object(service.time, "sleep") as sleep:
            record = service.tag_clip({"id": "1", "camera": "Front Door"})
        self.assertEqual(post.call_count, 3)
        self.assertEqual(record["summary"], "A cat")


class VocabularyAppendTests(TmpDataTestCase):
    def test_appends_without_duplicates_case_insensitively(self):
        vocab = store.add_vocabulary_tags(["Hedgehog", "hedgehog", " Mole "])
        self.assertIn("hedgehog", vocab)
        self.assertIn("mole", vocab)
        self.assertEqual(vocab.count("hedgehog"), 1)
        # the second call changes nothing
        again = store.add_vocabulary_tags(["hedgehog"])
        self.assertEqual(again.count("hedgehog"), 1)
        # and it is on disk
        with open(store.SETTINGS_FILE) as f:
            on_disk = json.load(f)["tag_vocabulary"]
        self.assertIn("hedgehog", on_disk)

    def test_concurrent_appends_all_survive(self):
        # parallel backfill threads must not lose each other's tags
        tags = [["tag-a", "shared"], ["tag-b", "shared"], ["tag-c"],
                ["tag-d"], ["tag-e"], ["tag-f"], ["tag-g"], ["tag-h"]]
        errors = []

        def run(ts):
            try:
                for t in ts:
                    store.add_vocabulary_tags([t])
            except Exception as exc:            # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=run, args=(ts,)) for ts in tags]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        vocab = store.load_settings()["tag_vocabulary"]
        for t in ["tag-a", "tag-b", "tag-c", "tag-d", "tag-e", "tag-f",
                  "tag-g", "tag-h", "shared"]:
            self.assertIn(t, vocab)
        self.assertEqual(vocab.count("shared"), 1)


class TagClipTests(TmpDataTestCase):
    def _write_record(self, clip_id, record):
        path = service._record_path(clip_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(record, f)

    def test_new_tags_applied_and_appended_to_vocabulary(self):
        # "person" off the vocabulary: the mock result brings it as a tag
        # the model added on its own. "motion" is never tagged any more
        # (29 December), so it must not appear or be appended.
        store.update_settings({"tag_vocabulary": ["vehicle"]})
        record = service.tag_clip({"id": "clip-1", "camera": "Front Door"},
                                  force_mock=True)
        self.assertEqual(record["tags"], ["person"])
        self.assertNotIn("motion", record["tags"])
        self.assertEqual(record["tag_origins"]["person"], "ai")
        vocab = store.load_settings()["tag_vocabulary"]
        self.assertIn("person", vocab)               # appended to the list
        self.assertNotIn("motion", vocab)
        # a recorded suggestion keeps the history of what the model offered
        statuses = {s["tag"]: s["status"] for s in record["suggestions"]}
        self.assertEqual(statuses["person"], "accepted")

    def test_tags_auto_applied_not_pending(self):
        record = service.tag_clip({"id": "clip-2", "camera": "Back Yard Pet"},
                                  force_mock=True)
        self.assertTrue(record["tags"])
        pending = [s for s in record["suggestions"] if s["status"] == "pending"]
        self.assertEqual(pending, [])

    def test_legacy_pending_suggestion_is_accepted_and_applied(self):
        # a record from before auto-apply: pending suggestion, no origins
        record = {"clip_id": "clip-3", "id": "clip-3", "tags": [],
                  "suggestions": [{"tag": "person", "status": "pending",
                                   "model": "old", "offered_at": "x",
                                   "decided_at": None}]}
        self._write_record("clip-3", record)
        out = service.tag_clip({"id": "clip-3", "camera": "Front Door"},
                               force_mock=True)
        statuses = {s["tag"]: s["status"] for s in out["suggestions"]}
        self.assertEqual(statuses["person"], "accepted")
        self.assertIn("person", out["tags"])

    def test_dismissed_tag_is_never_applied_again(self):
        record = {"clip_id": "clip-4", "id": "clip-4", "tags": [],
                  "suggestions": [{"tag": "person", "status": "dismissed",
                                   "model": "old", "offered_at": "x",
                                   "decided_at": "x"}],
                  "tag_origins": {}}
        self._write_record("clip-4", record)
        out = service.tag_clip({"id": "clip-4", "camera": "Front Door"},
                               force_mock=True)
        self.assertNotIn("person", out["tags"])

    def test_legacy_tags_count_as_ai_when_origins_added(self):
        # a record written before origins existed: its tags all came from
        # the tagger, so they default to "ai"
        record = {"clip_id": "clip-5", "id": "clip-5", "tags": ["vehicle"],
                  "suggestions": []}
        self._write_record("clip-5", record)
        out = service.tag_clip({"id": "clip-5", "camera": "Front Door"},
                               force_mock=True)
        self.assertEqual(out["tag_origins"]["vehicle"], "ai")


class UserTagTests(TmpDataTestCase):
    def test_add_creates_record_with_user_origin(self):
        record = service.add_clip_tag("clip-9", " Hedgehog ")
        self.assertEqual(record["tags"], ["hedgehog"])
        self.assertEqual(record["tag_origins"]["hedgehog"], "user")

    def test_ai_tag_keeps_its_origin_when_added_again(self):
        service.tag_clip({"id": "clip-10", "camera": "Front Door"},
                         force_mock=True)
        record = service.add_clip_tag("clip-10", "person")
        self.assertEqual(record["tag_origins"]["person"], "ai")

    def test_removed_tag_is_not_put_back_by_a_retag(self):
        service.tag_clip({"id": "clip-11", "camera": "Front Door"},
                         force_mock=True)
        record = service.remove_clip_tag("clip-11", "person")
        self.assertNotIn("person", record["tags"])
        again = service.tag_clip({"id": "clip-11", "camera": "Front Door"},
                                 force_mock=True)
        self.assertNotIn("person", again["tags"])

    def test_remove_missing_tag_raises(self):
        service.add_clip_tag("clip-12", "mole")
        with self.assertRaises(service.TaggingError):
            service.remove_clip_tag("clip-12", "hedgehog")
        with self.assertRaises(service.TaggingError):
            service.remove_clip_tag("clip-nope", "mole")

    def test_add_empty_tag_raises(self):
        with self.assertRaises(service.TaggingError):
            service.add_clip_tag("clip-13", "   ")


class TagEndpointsTests(TmpDataTestCase):
    def setUp(self):
        super().setUp()
        # The made-up tagger, which counts as an AI only when asked for.
        asked = mock.patch.dict(os.environ, AI_MOCK="1")
        asked.start()
        self.addCleanup(asked.stop)
        app = FastAPI()
        register_account(app)
        app.include_router(ai_router)
        self.client = TestClient(app)
        sign_in(self.client)

    def test_post_and_delete_user_tags(self):
        r = self.client.post("/api/ai/clips/clip-20/tags",
                             json={"tag": "Hedgehog"})
        self.assertEqual(r.status_code, 200)
        rec = r.json()
        self.assertEqual(rec["tags"], ["hedgehog"])
        self.assertEqual(rec["tag_origins"]["hedgehog"], "user")

        r = self.client.delete("/api/ai/clips/clip-20/tags/hedgehog")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["tags"], [])

        # removing again: no such tag on the clip
        r = self.client.delete("/api/ai/clips/clip-20/tags/hedgehog")
        self.assertEqual(r.status_code, 409)
        # deleting from a clip that was never tagged: 404
        r = self.client.delete("/api/ai/clips/clip-none/tags/hedgehog")
        self.assertEqual(r.status_code, 404)

    def test_post_empty_tag_is_rejected(self):
        r = self.client.post("/api/ai/clips/clip-21/tags", json={"tag": ""})
        self.assertEqual(r.status_code, 400)

    def test_ai_tags_are_applied_by_the_tagger(self):
        r = self.client.post("/api/ai/tag/clip-22",
                             json={"force_mock": True, "camera": "Front Door"})
        self.assertEqual(r.status_code, 200)
        rec = r.json()
        self.assertTrue(rec["tags"])
        for tag in rec["tags"]:
            self.assertEqual(rec["tag_origins"][tag], "ai")


class StripMotionTests(TmpDataTestCase):
    """The one-off migration that cleans 'motion' out of existing records
   . AI-origin and legacy tags go; user tags stay."""

    def _write(self, clip_id, record):
        path = service._record_path(clip_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(record, f)

    def test_strips_ai_and_legacy_motion_keeps_user(self):
        self._write("c-ai", {"clip_id": "c-ai", "tags": ["motion", "person"],
                             "suggestions": [{"tag": "motion",
                                              "status": "accepted"}],
                             "tag_origins": {"motion": "ai"}})
        self._write("c-legacy", {"clip_id": "c-legacy",
                                 "tags": ["motion", "pet"],
                                 "suggestions": []})
        self._write("c-user", {"clip_id": "c-user",
                               "tags": ["motion"], "suggestions": [],
                               "tag_origins": {"motion": "user"}})
        out = service.strip_motion_tags()
        self.assertEqual(out["tags_removed"], 2)     # ai + legacy
        self.assertEqual(out["records"], 2)          # user record untouched
        self.assertEqual(service.get_record("c-ai")["tags"], ["person"])
        self.assertEqual(service.get_record("c-ai")["suggestions"], [])
        self.assertNotIn("motion", service.get_record("c-ai")["tag_origins"])
        self.assertEqual(service.get_record("c-legacy")["tags"], ["pet"])
        kept = service.get_record("c-user")
        self.assertEqual(kept["tags"], ["motion"])   # the user's stays
        self.assertEqual(kept["tag_origins"]["motion"], "user")
        # running again changes nothing
        self.assertEqual(service.strip_motion_tags(),
                         {"records": 0, "tags_removed": 0})

    def test_strips_motion_from_clip_side_metadata_copy(self):
        # metadata_path(clip) puts a metadata.json next to the clip
        path = os.path.join(service.CLIPS_DIR, "metadata.json")
        with open(path, "w") as f:
            json.dump({"clip_id": "777", "tags": ["motion", "bird"],
                       "suggestions": []}, f)
        out = service.strip_motion_tags()
        self.assertEqual(out["tags_removed"], 1)
        with open(path) as f:
            self.assertEqual(json.load(f)["tags"], ["bird"])


if __name__ == "__main__":
    unittest.main()