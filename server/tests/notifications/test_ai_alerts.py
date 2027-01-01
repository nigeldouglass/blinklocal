"""The alerts that need the AI: a morning summary, and clips that fit what
someone described. Times are local (Europe/London)."""

import asyncio
import json
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.ai import connected, matching, service
from app.health import probes
from app.highlights import shelf
from app.notifications import api, channels, delivery, described, morning, people, state
from tests.notifications.test_delivery import HOUSE, Base

FOX = "a fox near the gate"


def at(*parts):
    return datetime(*parts).timestamp()


class DescribedTests(Base):
    def setUp(self):
        super().setUp()
        described.forget()
        self.asked, self.fits = [], [FOX]
        self.answer = threading.Event()
        self.answer.set()
        patch = mock.patch.object(matching, "matches", self.matches)
        patch.start()
        self.addCleanup(patch.stop)
        self.choose()

    def choose(self, **more):
        people.update_settings(self.ann, {
            "about": "chosen", "subjects": [],
            "described": {"enabled": True, "texts": [FOX]}, **more})

    def matches(self, clip, texts):
        self.asked.append((clip, list(texts)))
        self.answer.wait(5)
        if isinstance(self.fits, Exception):
            raise self.fits
        return self.fits

    def settle(self, after=0.0):
        """Look, let the AI answer, and look again."""
        self.run_due(after)
        for thread in threading.enumerate():
            if thread.name.startswith("described-"):
                thread.join(5)
        return self.run_due(after)

    def clip(self, *tags, **more):
        self.motion(**more)
        self.copied(more.get("clip_id", "11"))
        self.tagged(*tags, clip_id=more.get("clip_id", "11"), summary="A fox by a gate.")

    def test_a_clip_that_fits_is_sent_in_their_words(self):
        self.clip("animal", "fox")
        self.settle()
        (_, alert), = self.sent
        self.assertEqual(alert["title"], f"A fox near the gate at {HOUSE}")
        self.assertIn("A fox by a gate.", alert["message"])
        (clip, texts), = self.asked
        self.assertEqual((clip["camera"], clip["tags"], clip["summary"], texts),
                         (HOUSE, ["animal", "fox"], "A fox by a gate.", [FOX]))

    def test_one_that_does_not_fit_is_not(self):
        self.fits = []
        self.clip("cat")
        self.assertFalse(self.settle())
        self.assertEqual((self.sent, self.why(self.ann)), ([], ["not_chosen"]))

    def test_it_adds_to_the_usual_choice(self):
        self.choose(subjects=["animal"])
        self.fits = []
        self.clip("cat")
        self.settle()
        self.assertEqual(self.titles(), [f"Cat at {HOUSE}"])

    def test_a_slow_answer_holds_up_only_what_depends_on_it(self):
        self.answer.clear()
        ben = self.person("Ben", about="any")
        self.choose(subjects=["animal"])
        self.clip("cat")
        self.assertTrue(self.run_due())
        self.assertEqual(self.titles(), [f"Cat at {HOUSE}"])      # Ben's
        self.assertEqual(self.why(ben), ["sent"])
        self.assertFalse(self.run_due(delivery.AI_WAIT_SECONDS))
        self.assertEqual(self.titles("Ann"), [f"Cat at {HOUSE}"])
        self.answer.set()
        self.settle(200)
        self.assertEqual(len(self.titles("Ann")), 1)

    def test_an_ai_that_fails_leaves_the_other_alerts_alone(self):
        self.fits = service.TaggingError("no")
        self.choose(about="any")
        self.clip("cat")
        with self.assertLogs("notifications.described", "WARNING"):
            self.settle()
        self.assertEqual(self.titles(), [f"Cat at {HOUSE}"])

    def test_nothing_is_asked_when_it_could_not_be_sent_or_is_off(self):
        everyday = {"enabled": True, "start": "00:00", "end": "23:59"}
        for n, more in enumerate(({"described": {"enabled": False}},
                                  {"muted_cameras": [HOUSE]},
                                  {"quiet_hours": everyday})):
            with self.subTest(more=more):
                self.choose(muted_cameras=[], quiet_hours={"enabled": False})
                people.update_settings(self.ann, more)
                self.clip("fox", clip_id=str(20 + n), ago=5.0 + 10 * n)
                with mock.patch.object(delivery.settings_store, "in_quiet_hours",
                                       lambda q, now: q["enabled"]):
                    self.settle()
        self.assertEqual((self.asked, self.sent), ([], []))

    def test_it_is_asked_once_for_two_people_with_the_same_words(self):
        self.person("Ben", about="chosen", subjects=[],
                    described={"enabled": True, "texts": [FOX]})
        self.clip("fox")
        self.settle()
        self.assertEqual((len(self.asked), len(self.sent)), (1, 2))

    def test_it_gets_through_just_after_something_ordinary(self):
        self.choose(about="any")
        self.fits = []
        self.clip("person", clip_id="1", ago=60)
        self.settle()
        self.fits = [FOX]
        self.clip("fox", clip_id="2")
        self.settle()
        self.assertEqual(self.titles(), [f"Person at {HOUSE}", f"A fox near the gate at {HOUSE}"])

    def test_choices_are_checked_and_tidied(self):
        kept = people.update_settings(self.ann, {"described": {
            "texts": ["  a   red van ", "A red van", "a cat"]}})["described"]
        self.assertEqual(kept, {"enabled": True, "texts": ["a red van", "a cat"]})
        for bad in ({}, {"texts": "x"}, {"texts": ["ab"]}, {"texts": ["x" * 81]},
                    {"texts": [f"thing {n}" for n in range(11)]}, {"enabled": 1},
                    {"other": 1}, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                people.update_settings(self.ann, {"described": bad})


class MatchingTests(Base):
    CLIP = {"camera": "Gate", "timestamp": "2026-12-20T02:10:00+00:00",
            "tags": ["fox"], "summary": 'A fox says "hello".'}

    def ask(self, *answers):
        replies = iter(answers)
        self.calls = []

        def post(url, payload, key, timeout):
            self.calls.append((url, payload))
            return next(replies)
        with mock.patch.object(service, "_post_json", post), \
                mock.patch.object(time, "sleep"):
            return matching.matches(self.CLIP, [FOX, "a cat"])

    @staticmethod
    def said(text):
        return 200, json.dumps({"choices": [{"message": {"content": text}}]})

    def test_it_sends_words_only_and_reads_the_numbers(self):
        self.assertEqual(self.ask(self.said('```json\n{"fits": [1, 7]}\n```')), [FOX])
        (url, payload), = self.calls
        self.assertEqual(url, "http://ai.test/v1/chat/completions")
        prompt = payload["messages"][0]["content"]
        self.assertIsInstance(prompt, str)
        for part in ("Gate", "02:10 AM", FOX, "2. "):
            self.assertIn(part, prompt)
        self.assertEqual(self.ask(self.said('{"fits": []}')), [])

    def test_a_server_short_of_room_is_asked_again(self):
        self.assertEqual(self.ask((507, "no room"), self.said('{"fits": [2]}')), ["a cat"])
        with self.assertRaises(service.TaggingError):
            self.ask(*[(507, "no room")] * 4)

    def test_rubbish_is_an_error_not_a_match(self):
        for answer in (self.said("yes, 1"), self.said('{"fits": "1"}'), (200, "x"), (500, "x")):
            with self.subTest(answer=answer), self.assertRaises(service.TaggingError):
                self.ask(answer)

    def test_a_clip_nothing_is_known_about_is_not_asked_about(self):
        self.assertEqual(matching.matches({"camera": "Gate"}, [FOX]), [])


class ConnectedTests(Base):
    def setUp(self):
        super().setUp()
        connected.forget()
        self.addCleanup(connected.forget)
        self.ai["ai_server_url"] = "http://127.0.0.1:9"

    def test_it_must_be_set_up_and_answer(self):
        for answers, expected in ((True, True), (None, True), (False, False)):
            connected.forget()
            with mock.patch.object(probes, "ai_answers", return_value=answers) as ask:
                self.assertIs(connected.connected(), expected)
                self.assertIs(connected.can_match(), expected)
                ask.assert_called_once()                # kept for a minute
        self.ai["ai_server_url"] = ""
        self.assertFalse(connected.connected())

    def test_an_online_service_is_never_contacted_to_find_out(self):
        self.ai.update(ai_server_url="", default_model="m", models=[
            {"name": "m", "service": next(iter(connected.store.ONLINE_SERVICES))}])
        with mock.patch.object(probes, "ai_answers", side_effect=AssertionError):
            self.assertTrue(connected.connected())

    def test_a_server_that_only_tags_cannot_match(self):
        self.ai["mode"] = "plain"
        with mock.patch.object(probes, "ai_answers", return_value=True):
            self.assertEqual((connected.connected(), connected.can_match()), (True, False))

    def test_the_page_is_told(self):
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[api.me] = lambda: {"id": self.ann}
        with mock.patch.object(probes, "ai_answers", return_value=False):
            self.assertEqual(TestClient(app).get("/api/notifications/me/ai").json(), {
                "connected": False, "can_match": False, "tags_new_clips": True,
                "online": False})


class MorningTests(Base):
    def setUp(self):
        super().setUp()
        self.found, self.on = [], True
        for patch in (mock.patch.object(morning, "_library", lambda: self.found),
                      mock.patch.object(connected, "connected", lambda: self.on),
                      mock.patch.object(shelf.config, "DATA_DIR", self.dir)):
            patch.start()
            self.addCleanup(patch.stop)
        people.update_settings(self.ann, {"morning": {"enabled": True}})

    def clip(self, *when, tags=("hedgehog",), camera=HOUSE):
        clip_id = f"v{len(self.found)}"
        self.found.append({"id": clip_id, "camera": camera, "tags": list(tags),
                           "timestamp": datetime.fromtimestamp(
                               at(*when), timezone.utc).isoformat()})
        return clip_id

    def look(self, *when):
        raised = morning.look(at(*when))
        asyncio.run(delivery.run_due(at(*when) + 1))
        return raised

    def text(self):
        return self.sent[-1][1]["message"]

    def test_what_it_says(self):
        for hour in (19, 22):
            self.clip(2026, 12, 20, hour)
        self.clip(2026, 12, 20, 22, 5)                      # the same visit
        fox = self.clip(2026, 12, 21, 2, 10, tags=["fox"])
        self.clip(2026, 12, 21, 3, tags=["animal"])
        self.clip(2026, 12, 20, 15, tags=["bird"])          # the afternoon
        self.clip(2026, 12, 21, 8, 1, tags=["bird"])        # after the summary
        with open(self.clips.thumb_path(fox), "wb") as fh:
            fh.write(b"jpg")
        self.assertEqual(self.look(2026, 12, 21, 8, 2), 1)
        alert = self.sent[0][1]
        self.assertEqual(set(alert), set(channels.ALERT_KEYS))
        self.assertEqual((alert["kind"], alert["title"]), ("morning", "Last night"))
        self.assertEqual(alert["message"], "2 hedgehog visits and a fox at 2:10 AM. 1 more "
                         "visit by an animal the AI couldn't name. 5 clips in all.")
        self.assertEqual(alert["picture_path"], str(self.clips.thumb_path(fox)))
        self.assertEqual(alert["url"], "http://home:8090/#/highlights")

    def test_quiet_nights_and_unchecked_clips(self):
        self.look(2026, 12, 21, 8)
        self.assertEqual(self.text(), "Nothing was recorded.")
        self.clip(2026, 12, 22, 1, tags=["wind"])
        self.look(2026, 12, 22, 8)
        self.assertEqual(self.text(), "No animals were seen. 1 clip in all.")
        self.clip(2026, 12, 23, 1, tags=[])
        self.look(2026, 12, 23, 8)
        self.assertEqual(self.text(), "1 clip in all. The AI hasn't checked any of them yet.")

    def test_once_a_day_from_the_chosen_time_until_noon(self):
        self.assertEqual([self.look(2026, 12, 21, h) for h in (7, 8, 9)], [0, 1, 0])
        self.assertEqual([self.look(2026, 12, 22, h) for h in (12, 20)], [0, 0])
        self.assertEqual(self.look(2026, 12, 23, 11), 1)
        self.assertEqual(len(self.sent), 2)

    def test_only_while_the_ai_is_connected(self):
        self.on = False
        self.assertEqual(self.look(2026, 12, 21, 8), 0)
        self.on = True
        self.assertEqual(self.look(2026, 12, 21, 9), 1)

    def test_only_for_those_who_asked_and_without_their_muted_cameras(self):
        ben = self.person("Ben", muted_cameras=[HOUSE], morning={"enabled": True})
        self.person("Cat")
        self.clip(2026, 12, 21, 1)
        self.assertEqual(self.look(2026, 12, 21, 8), 2)
        said = {name: a["message"] for name, a in self.sent}
        self.assertEqual(said, {"Ann": "A hedgehog at 1:00 AM. 1 clip in all.",
                                "Ben": "Nothing was recorded."})
        self.assertEqual(len(state.recent_events(20, ben)), 1)

    def test_it_waits_for_quiet_hours_to_end(self):
        people.update_settings(self.ann, {"quiet_hours": {
            "enabled": True, "start": "22:00", "end": "09:00"}})
        self.assertEqual(self.look(2026, 12, 21, 8), 0)
        self.assertEqual(self.look(2026, 12, 21, 9), 1)

    def test_it_opens_the_nights_video_and_waits_a_little_for_it(self):
        videos = shelf.Shelf()
        videos.save_settings({"auto": True, "time": "08:00"})
        self.assertEqual([self.look(2026, 12, 21, 8, m) for m in (0, 14, 15)], [0, 0, 1])
        self.assertTrue(self.sent[0][1]["url"].endswith("#/highlights"))
        with mock.patch.object(shelf.Shelf, "get", lambda s, i: {"id": i}):
            self.assertEqual(self.look(2026, 12, 22, 8), 1)
        self.assertTrue(self.sent[1][1]["url"].endswith("#/highlights/2026-12-21-night"))

    def test_the_time_has_to_be_a_morning(self):
        people.update_settings(self.ann, {"morning": {"time": "06:30"}})
        self.assertEqual(people.get_settings(self.ann)["morning"],
                         {"enabled": True, "time": "06:30"})
        for bad in ({}, {"time": "13:00"}, {"time": "03:59"}, {"time": ""},
                    {"enabled": "yes"}, {"other": 1}, []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                people.update_settings(self.ann, {"morning": bad})


del Base        # its tests run in test_delivery.py

if __name__ == "__main__":
    unittest.main()
