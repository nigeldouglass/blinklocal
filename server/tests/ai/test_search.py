"""Search by description: words, time, and the optional model at home."""

import datetime
import json
import os
import time
import unittest
from unittest import mock

from app.ai import embed, search, service, store
from tests.ai.test_model_edit import Base

NOW = datetime.datetime(2026, 12, 30, 12, 0, tzinfo=datetime.timezone.utc)


class FixedNow(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 30, 12, 0, tzinfo=datetime.timezone.utc)


class SearchBase(Base):
    def setUp(self):
        super().setUp()
        search._docs.clear()
        p = mock.patch.object(search.datetime, "datetime", FixedNow)
        p.start()
        self.addCleanup(p.stop)
        embed._cache.update(path=None, model=None, clips={})
        embed._state.update(filling=False, not_before=0.0)
        self.clips = []
        for cid, at, camera, summary, tags in (
            ("bincat", "2026-12-29T22:25:00", "House", "A cat walks past a blue trash can at night.", ["cat"]),
            ("daycat", "2026-12-29T10:00:00", "House", "A tabby cat sits on the lawn.", ["cat"]),
            ("dogwalk", "2026-12-07T18:14:00", "House", "A man walks across the patio carrying a small dog.", ["person", "dog"]),
            ("parcel", "2026-12-10T19:21:00", "Side Gate", "A person leaves a cardboard box by the door.", ["person", "package"]),
            ("hog", "2026-12-28T01:06:00", "Log Pile 2", "A hedgehog feeds from a bowl in a nest box.", ["hedgehog", "animal"]),
            ("nobody", "2026-12-28T03:00:00", "Log Pile 2", "The straw is still, with no people, cats or dogs visible.", []),
            ("robin", "2026-12-27T15:48:00", "Pear Tree", "A small bird hops about, then flies off.", ["bird"]),
            ("boxview", "2026-12-26T21:00:00", "Upper nest box", "A static view of the yard with no visible activity.", []),
        ):
            self.clips.append({"id": cid, "timestamp": at + "+00:00", "camera": camera})
            service._save_record({"clip_id": cid, "summary": summary, "tags": tags})

    def ids(self, q):
        return [c["id"] for c in search.search(q, self.clips)["clips"]]


class WordTests(SearchBase):
    def test_meaning(self):
        for q, first in (("cat at night by the bins", "bincat"),
                         ("someone carrying a dog", "dogwalk"),
                         ("moggy on the grass", "daycat"),
                         ("hedgehog eating", "hog"),
                         ("hedghog", "hog"),
                         ("courier with a parcel", "parcel"),
                         ("birds flying", "robin")):
            self.assertEqual(self.ids(q)[:1], [first], q)

    def test_what_is_not_there_is_not_found(self):
        for q in ("fox in the garden", "elephant", "", "the", "???"):
            self.assertEqual(self.ids(q), [], q)
        self.assertNotIn("nobody", self.ids("cat"))         # "no ... cats"
        self.assertNotIn("nobody", self.ids("hedgehog"))    # only the camera
        self.assertEqual(self.ids("bird"), ["robin"])       # not a bird box

    def test_what_could_not_be_made_out_is_not_found(self):
        for n, text in enumerate((
                "The view is blurred, making it impossible to identify any person, animal or vehicle.",
                "The camera is unable to show whether a vehicle is there.",
                "It is difficult to tell a vehicle from a wall.",
                "Neither a person nor a vehicle is in view.")):
            self.clips.append({"id": f"blur{n}", "timestamp": "2026-12-26T22:00:00+00:00", "camera": "House"})
            service._save_record({"clip_id": f"blur{n}", "summary": text, "tags": []})
        self.assertEqual(self.ids("car on the drive"), [])

    def test_time_is_a_limit(self):
        self.assertEqual(self.ids("cat in the morning"), ["daycat"])
        self.assertEqual(self.ids("cat last night"), ["bincat"])
        self.assertEqual(self.ids("cat today"), [])
        self.assertEqual(self.ids("yesterday morning"), ["daycat"])
        self.assertEqual(self.ids("7th december"), ["dogwalk"])
        self.assertEqual(self.ids("hedgehog sunday night"), ["hog"])   # Monday, 1 AM
        self.assertEqual(self.ids("person at side gate"), ["parcel"])

    def test_damaged_records_and_changes(self):
        with open(service._record_path("robin"), "w") as f:
            f.write("[1, 2]")
        self.clips.append({"id": "odd", "timestamp": None})
        self.assertEqual(self.ids("bird"), [])
        service._save_record({"clip_id": "robin", "summary": "A bird.", "tags": None})
        os.utime(service._record_path("robin"), (1, 1))
        self.assertEqual(self.ids("bird"), ["robin"])


class ModelTests(SearchBase):
    def setUp(self):
        super().setUp()
        store.update_settings({"ai_server_url": "http://127.0.0.1:1"})
        store.add_model({"name": "meaning"})
        self.asked = []
        # More clips, so that there is something to stand out from.
        for n in range(12):
            self.clips.append({"id": f"x{n}", "timestamp": "2026-12-01T12:00:00+00:00"})

    def reply(self, url, payload, *_a):
        self.asked.append(url)
        return 200, json.dumps({"data": [
            {"index": i, "embedding": [1.0, 0.0] if "bird hops" in t or t == "feathered friend"
             else [0.0, 1.0]} for i, t in enumerate(payload["input"])]})

    def test_not_used_unless_chosen(self):
        with mock.patch.object(service, "_post_json", self.reply):
            self.assertEqual(self.ids("feathered friend"), [])
        self.assertEqual(self.asked, [])

    def test_finds_by_meaning_once_the_clips_are_done(self):
        store.update_settings({"search_model": "meaning"})
        with mock.patch.object(service, "_post_json", self.reply):
            self.assertEqual(self.ids("feathered friend"), [])
            for _ in range(200):
                if not embed._state["filling"]:
                    break
                time.sleep(.01)
            got = search.search("feathered friend", self.clips)
            self.assertEqual([c["id"] for c in got["clips"]], ["robin"])
            self.assertEqual(got["by"], "words and model")
            self.assertEqual(self.ids("feathered friend today"), [])
        self.assertEqual(set(self.asked), {"http://127.0.0.1:1/v1/embeddings"})
        self.assertEqual(os.stat(embed._path()).st_mode & 0o777, 0o600)

    def test_words_still_work_when_the_server_fails(self):
        store.update_settings({"search_model": "meaning"})
        with mock.patch.object(service, "_post_json", return_value=(500, "no")):
            self.assertEqual(self.ids("moggy on the grass")[:1], ["daycat"])

    def test_never_an_online_model(self):
        store.add_model({"name": "big", "service": "openai", "api_key": "k"})
        with self.assertRaises(store.SettingsError):
            store.update_settings({"search_model": "big"})
        s = store.load_settings()
        s["search_model"] = "big"           # as if the file had been edited
        store.save_settings(s)
        with mock.patch.object(service.urllib.request, "build_opener") as opener:
            self.ids("feathered friend")
        opener.assert_not_called()

    def test_the_choice_follows_the_model(self):
        store.update_settings({"search_model": "meaning"})
        store.update_model("meaning", {"name": "sense"})
        self.assertEqual(store.load_settings()["search_model"], "sense")
        store.update_model("sense", {"service": "openai", "api_key": "k"})
        self.assertEqual(store.load_settings()["search_model"], "")


if __name__ == "__main__":
    unittest.main()
