"""Tests for the wasted recordings sums. Run from server/ with
TZ=Europe/London."""

import datetime
import os
import tempfile
import unittest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="wasted-test-"))

from app.wasted import counting  # noqa: E402

TODAY = datetime.date(2026, 12, 31)


def rec(tags=(), mine=(), **more):
    return {"tags": [*tags, *mine], "tagged_at": "2026-12-30T10:00:00Z", "mode": "auto",
            "tag_origins": {**{t: "ai" for t in tags}, **{t: "user" for t in mine}}, **more}


def clip(cid, when="2026-12-30T20:00:00", **more):
    return {"id": cid, "camera": "House", "timestamp": when + "+00:00",
            "state": "done", "duration": 10.4, "size": 1000, **more}


def report(pairs, **kw):
    records = {c["id"]: r for c, r in pairs}
    return counting.report([c for c, _ in pairs], records.get, today=TODAY, **kw)


class KindTests(unittest.TestCase):
    def kind(self, record, gave_up=False, **more):
        return counting.kind_of(clip("1", **more), record, gave_up)

    def test_only_scenery_is_empty(self):
        self.assertEqual(self.kind(rec()), "empty")
        self.assertEqual(self.kind(rec(["Night", "wall", "obstruction", "wind"])), "empty")

    def test_anything_else_is_something(self):
        for tag in ("cat", "animal", "vehicle", "balloon"):
            self.assertEqual(self.kind(rec(["night", tag])), "found", tag)

    def test_a_persons_own_tag_counts_even_when_it_is_scenery(self):
        self.assertEqual(self.kind(rec(mine=["wall"])), "found")

    def test_never_empty_without_an_answer_from_the_ai(self):
        self.assertEqual(self.kind(None), "waiting")
        self.assertEqual(self.kind({"tags": ["cat"], "tag_origins": {"cat": "user"}}), "waiting")
        self.assertEqual(self.kind(rec(mode="mock")), "waiting")
        self.assertEqual(self.kind(None, state="failed"), "failed")
        self.assertEqual(self.kind(None, gave_up=True), "failed")
        self.assertEqual(self.kind(rec(), source="live"), "live")

    def test_an_answer_beats_an_older_failure(self):
        self.assertEqual(self.kind(rec(["cat"]), gave_up=True), "found")

    def test_blocked_words_are_scenery_but_never_an_animal(self):
        out = report([(clip("a"), rec(["fence"])), (clip("b"), rec(["bird"]))],
                     scenery=["fence", "bird"])
        self.assertEqual(out["cameras"][0]["ids"]["empty"], ["a"])


class ReportTests(unittest.TestCase):
    def many(self, empty, found, when="2026-12-{:02d}T20:00:00", tags=()):
        return ([(clip(f"e{i}", when.format(i % 20 + 1)), rec(tags)) for i in range(empty)]
                + [(clip(f"f{i}", when.format(i % 20 + 1)), rec(["cat"])) for i in range(found)])

    def test_left_out_clips_do_not_move_the_share(self):
        pairs = self.many(15, 5) + [(clip("w"), None), (clip("l", source="live"), rec()),
                                    (clip("x", state="failed"), None)]
        row = report(pairs)["cameras"][0]
        self.assertEqual(row["share"], 0.75)
        self.assertEqual(row["counts"], {"empty": 15, "found": 5, "waiting": 1,
                                         "failed": 1, "live": 1})
        self.assertEqual(row["clips"], 23)
        self.assertEqual((row["seconds"], row["bytes"]), (156, 15000))

    def test_few_clips_give_no_share_and_no_advice(self):
        row = report(self.many(19, 0))["cameras"][0]
        self.assertIsNone(row["share"])
        self.assertEqual(row["advice"], [])

    def test_unknown_length_and_size_are_said(self):
        row = report([(clip("a", duration=None, size=None), rec()), (clip("b"), rec())])["cameras"][0]
        self.assertEqual((row["seconds"], row["no_length"], row["no_size"]), (10, 1, 1))

    def test_period_uses_local_days(self):
        # 23:30 UTC in summer is already the next day in London.
        pairs = [(clip("a", "2026-06-30T23:30:00"), rec())]
        day = datetime.date(2026, 7, 1)
        self.assertEqual(len(report(pairs, start=day, end=day)["cameras"]), 1)
        self.assertEqual(report(pairs + [(clip("b", "2026-06-01T10:00:00"), rec())],
                                end=datetime.date(2026, 6, 30))["cameras"][0]["clips"], 1)

    def test_seven_days_includes_today(self):
        pairs = [(clip("a", "2026-12-25T00:10:00"), rec()), (clip("b", "2026-12-24T23:50:00"), rec())]
        self.assertEqual(report(pairs, days=7)["cameras"][0]["ids"]["empty"], ["a"])

    def advice(self, pairs):
        return [a["id"] for a in report(pairs)["cameras"][0]["advice"]]

    def test_advice_follows_the_figures(self):
        self.assertEqual(self.advice(self.many(5, 40)), [])
        self.assertEqual(self.advice(self.many(20, 20)), ["sensitivity"])
        self.assertEqual(self.advice(self.many(20, 0, tags=["obstruction"])),
                         ["blocked", "hours", "sensitivity"])
        self.assertIn("wind", self.advice(self.many(20, 20, tags=["wind"])))

    def test_one_bad_night_is_not_a_fault_in_the_settings(self):
        self.assertEqual(self.advice(self.many(30, 5, when="2026-12-29T03:00:00")), ["one_day"])

    def test_damaged_records_and_dates(self):
        out = report([(clip("a"), ["not a record"]), (dict(clip("b"), timestamp="?"), rec())])
        self.assertEqual(out["cameras"][0]["counts"]["waiting"], 1)
        self.assertEqual(out["undated"], 1)

    def test_no_clips(self):
        self.assertEqual(report([])["cameras"], [])


if __name__ == "__main__":
    unittest.main()
