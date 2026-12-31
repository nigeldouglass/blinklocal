"""Tests for the diary's sums. Run from server/ with TZ=Europe/London."""

import datetime
import os
import re
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="diary-test-"))

from tests import APP_DIR
from app.diary import counting  # noqa: E402

NOW = datetime.datetime(2026, 12, 31, 1, 0)


def clip(cid, when, tags, camera="House", mine=()):
    return {"id": cid, "camera": camera, "timestamp": when + "+00:00",
            "tags": list(tags) + list(mine),
            "tag_origins": {**{t: "ai" for t in tags}, **{t: "user" for t in mine}}}


class LondonTime(unittest.TestCase):
    def setUp(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/London"
        time.tzset()

        def restore():
            os.environ.pop("TZ") if old is None else os.environ.update(TZ=old)
            time.tzset()
        self.addCleanup(restore)


class IdentifyTests(unittest.TestCase):
    def check(self, tags, animals, maybe=(), mine=()):
        self.assertEqual(counting.identify(clip("1", "2026-12-30T20:00:00", tags, mine=mine)),
                         (list(animals), list(maybe)))

    def test_general_words_give_way_to_a_named_animal(self):
        self.check(["animal", "rodent", "hedgehog", "night"], ["hedgehog"])
        self.check(["animal", "pet", "cat"], ["cat"])

    def test_two_animals_from_the_ai_are_unsure(self):
        self.check(["animal", "rat", "hedgehog"], ["unsure"], ["hedgehog", "rat"])

    def test_only_a_general_word_is_unsure(self):
        self.check(["animal", "rodent"], ["unsure"], ["rodent"])
        self.check(["pet"], ["unsure"], ["animal"])

    def test_animals_not_found_here(self):
        self.check(["porcupine", "hedgehog"], ["hedgehog"])
        self.check(["possum", "animal"], ["unsure"], ["possum"])
        self.check(["animal"], ["possum"], mine=["possum"])

    def test_a_persons_tags_settle_it(self):
        self.check(["rat", "mouse"], ["hedgehog"], mine=["hedgehog"])
        self.check(["rat"], ["cat", "hedgehog"], mine=["hedgehog", "cat"])

    def test_no_animal(self):
        self.check(["person", "night"], [])
        self.check([], [])

    def test_same_animals_as_the_page(self):
        js = (APP_DIR / "static/js/views.js").read_text(encoding="utf-8")
        named = re.search(r"var ANIMALS = \[(.*?)\]", js, re.S).group(1)
        self.assertEqual(set(re.findall(r'"(\w+)"', named)),
                         set(counting.ANIMALS + counting.GENERIC))


class VisitTests(LondonTime):
    def test_ten_minutes_joins_and_more_starts_a_new_visit(self):
        v = counting.find_visits([
            clip("c", "2026-12-30T20:20:01", ["hedgehog"]),
            clip("a", "2026-12-30T20:00:00", ["hedgehog"]),
            clip("b", "2026-12-30T20:10:00", ["hedgehog"])])
        self.assertEqual([[c["id"] for c in x["clips"]] for x in v], [["a", "b"], ["c"]])

    def test_a_chain_can_be_longer_than_ten_minutes(self):
        v = counting.find_visits([clip(str(m), "2026-12-30T20:%02d:00" % m, ["rat"])
                                  for m in range(0, 60, 9)])
        self.assertEqual(len(v), 1)

    def test_other_cameras_and_animals_are_separate(self):
        v = counting.find_visits([
            clip("a", "2026-12-30T20:00:00", ["hedgehog"]),
            clip("b", "2026-12-30T20:01:00", ["hedgehog"], camera="Gate"),
            clip("c", "2026-12-30T20:02:00", ["cat"]),
            clip("d", "2026-12-30T20:03:00", ["hedgehog"], camera="House ")])
        self.assertEqual([(x["animal"], x["camera"], len(x["clips"])) for x in v],
                         [("hedgehog", "House", 2), ("hedgehog", "Gate", 1), ("cat", "House", 1)])

    def test_unreadable_times_are_left_out(self):
        bad = clip("a", "soon", ["cat"])
        self.assertEqual(counting.find_visits([bad]), [])
        self.assertEqual(counting.diary([bad], now=NOW)["visits"], 0)


class DiaryTests(LondonTime):
    def test_a_night_is_noon_to_noon_with_first_and_last(self):
        d = counting.diary([
            clip("a", "2026-12-28T11:49:00", ["cat"]),
            clip("b", "2026-12-28T12:00:00", ["cat"]),
            clip("c", "2026-12-28T22:00:00", ["hedgehog"]),
            clip("d", "2026-12-29T05:00:00", ["hedgehog"])], now=NOW)
        self.assertEqual([(n["night"], n["visits"], n["first"]["clip"], n["last"]["clip"])
                          for n in d["nights"]],
                         [("2026-12-28", 3, "b", "d"), ("2026-12-27", 1, "a", "a")])
        self.assertEqual(d["hours"][22], 1)
        self.assertEqual(d["tonight"], "2026-12-30")

    def test_summer_hours_are_local(self):
        d = counting.diary([clip("a", "2026-07-01T21:30:00", ["fox"])],
                           now=datetime.datetime(2026, 7, 5, 20))
        self.assertEqual(d["hours"].index(1), 22)

    def test_periods(self):
        clips = [clip(str(n), "2026-12-%02dT20:00:00" % n, ["cat"]) for n in range(1, 31)]
        self.assertEqual(counting.diary(clips, days=7, now=NOW)["visits"], 7)
        date = datetime.date
        for start, end, n in ((date(2026, 12, 3), date(2026, 12, 5), 3),
                              (date(2026, 12, 5), date(2026, 12, 3), 3),
                              (date(2026, 12, 28), None, 3),
                              (None, date(2026, 12, 2), 2),
                              (date(2027, 1, 5), date(2027, 1, 6), 1)):
            self.assertEqual(counting.diary(clips, start=start, end=end, now=NOW)["visits"], n)

    def test_unsure_is_kept_apart(self):
        d = counting.diary([clip("a", "2026-12-30T20:00:00", ["cat"]),
                            clip("b", "2026-12-30T21:00:00", ["rat", "mouse"]),
                            clip("c", "2026-12-30T22:00:00", [])], now=NOW)
        self.assertEqual((d["visits"], [a["animal"] for a in d["animals"]]), (1, ["cat"]))
        self.assertEqual((d["unsure"], d["untagged"], d["clips"]), ({"visits": 1, "clips": 1}, 1, 3))
        one = counting.diary([clip("b", "2026-12-30T21:00:00", ["rat", "mouse"])],
                             animal="unsure", now=NOW)
        self.assertEqual(one["visit_list"][0]["maybe"], ["rat", "mouse"])

    def test_trend_needs_enough_finished_weeks(self):
        # 30 Nov 2026 is a Monday: four full weeks end on 27 Dec.
        clips = [clip(str(n), (datetime.datetime(2026, 11, 30, 20)
                 + datetime.timedelta(days=n)).isoformat(), ["cat"]) for n in range(31)]
        t = counting.diary(clips, now=NOW)["trend"]
        self.assertTrue(t["enough"])
        self.assertEqual([w["visits"] for w in t["weeks"]], [7, 7, 7, 7])
        self.assertEqual(t["weeks"][-1]["end"], "2026-12-27")
        t = counting.diary(clips, days=21, now=NOW)["trend"]
        self.assertEqual((t["enough"], t["weeks"], t["full_weeks"]), (False, [], 2))
        few = counting.diary(clips[::4], now=NOW)["trend"]
        self.assertFalse(few["enough"])

    def test_when_and_where_each_was_last_seen(self):
        d = counting.diary([clip("a", "2026-12-29T20:00:00", ["cat"], camera="Gate"),
                            clip("b", "2026-12-30T20:00:00", ["cat"], camera="Drive"),
                            clip("c", "2026-12-30T20:05:00", ["cat"], camera="Drive"),
                            clip("d", "2026-12-30T21:00:00", ["fox"], camera="Gate")], now=NOW)
        cat = d["animals"][0]
        self.assertEqual(cat["latest"], {"clip": "c", "camera": "Drive", "time": "2026-12-30T20:05:00"})
        self.assertEqual({c["name"]: c["last"] for c in cat["cameras"]},
                         {"Drive": "2026-12-30T20:05:00", "Gate": "2026-12-29T20:00:00"})

    def test_no_clips(self):
        d = counting.diary([], days=7, now=NOW)
        self.assertEqual((d["visits"], d["animals"], d["nights"]), (0, [], []))


class RouteTests(unittest.TestCase):
    def test_answers_and_checks_its_input(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.clips.store import ClipStore
        from app.diary import router

        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        self.assertEqual(client.get("/api/diary").status_code, 503)
        with tempfile.TemporaryDirectory() as tmp:
            app.state.clip_store = ClipStore(tmp + "/clips", tmp + "/index.json")
            self.assertEqual(client.get("/api/diary?days=7").json()["visits"], 0)
            for bad, code in (("days=0", 422), ("start=yesterday", 422), ("animal=unicorn", 404)):
                self.assertEqual(client.get("/api/diary?" + bad).status_code, code)


if __name__ == "__main__":
    unittest.main()
