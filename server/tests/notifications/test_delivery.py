"""Who is told about a clip, when, and in what words."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="delivery-test-"))

from app.account import store as accounts
from app.ai import service
from app.ai import store as ai_store
from app.clips.store import ClipStore
from app.notifications import (api, channels, delivery, people, settings_store,
                               state)

HOUSE = "Upper nest box"


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = self.dir = tmp.name
        self.sent = []
        self.now = time.time()
        self.clips = ClipStore(d + "/clips", d + "/clips_index.json")

        async def send(alert, user):
            self.sent.append((user["name"], alert))

        ai = {**ai_store.DEFAULTS, "ai_server_url": "http://ai.test"}
        for patch in (
                mock.patch.dict(os.environ, {"DATA_DIR": d, "APP_URL": "http://home:8090"}),
                mock.patch.object(settings_store, "DATA_DIR", d),
                mock.patch.object(settings_store, "SETTINGS_FILE", d + "/settings.json"),
                mock.patch.object(state, "DATA_DIR", d),
                mock.patch.object(state, "STATE_FILE", d + "/state.json"),
                mock.patch.object(ai_store, "AI_DIR", d + "/ai"),
                mock.patch.object(ai_store, "load_settings", lambda: dict(ai)),
                mock.patch.object(delivery, "_clips", self.clips),
                mock.patch.dict(channels._channels, {}, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.ai = ai
        channels.register("test", "Test", send, lambda: True, default_on=True)
        self.ann = accounts.create_user("ann@example.test", "password1", "Ann", "admin")["id"]

    def person(self, name="Ben", **choices):
        uid = accounts.create_user(f"{name}@example.test", "password1", name)["id"]
        if choices:
            people.update_settings(uid, choices)
        return uid

    def motion(self, clip_id="11", ago=5.0, camera=HOUSE, listed=True):
        at = iso(self.now - ago)
        if listed:
            self.clips.merge_manifest([{"id": clip_id, "camera": camera,
                                        "timestamp": at, "size": 9}])
        with state._lock:
            st = state.load()
            event = state.add_event(st, camera, "motion", f"Motion at {camera}")
            event.update(time=at, clip_time=at, noted_at=self.now)
            state.save(st)

    def copied(self, clip_id="11"):
        with open(self.clips.thumb_path(clip_id), "wb") as fh:
            fh.write(b"jpg")
        self.clips.update(clip_id, state="done", cached=True, thumbnail_cached=True)

    def tagged(self, *tags, clip_id="11", summary=""):
        service._save_record({"clip_id": clip_id, "tags": list(tags),
                              "summary": summary, "tagged_at": "now"})

    def run_due(self, after=0.0):
        return asyncio.run(delivery.run_due(self.now + after))

    def titles(self, name=None):
        return [a["title"] for n, a in self.sent if name in (None, n)]

    def why(self, uid):
        return [e["people"].get(uid, {}).get("status") for e in state.load()["events"]]


class ClipAlertTests(Base):
    def test_waits_for_the_ai_then_sends_one_alert_with_everything(self):
        self.motion()
        self.assertTrue(self.run_due())
        self.copied()
        self.assertTrue(self.run_due(20))
        self.assertEqual(self.sent, [])
        self.tagged("night", "animal", "hedgehog", summary="A hedgehog walks past.")
        self.assertFalse(self.run_due(30))
        self.assertFalse(self.run_due(200))
        (name, alert), = self.sent
        self.assertEqual(set(alert), set(channels.ALERT_KEYS))
        self.assertEqual((name, alert["title"], alert["summary"]),
                         ("Ann", "Hedgehog at Upper nest box", "A hedgehog walks past."))
        self.assertRegex(alert["message"], r"^A hedgehog walks past\.\n\d+:\d\d [AP]M")
        self.assertEqual(alert["picture_path"], str(self.clips.thumb_path("11")))
        self.assertEqual(alert["url"], "http://home:8090/#/clip/11")
        self.assertEqual(alert["clip_id"], "11")

    def test_a_slow_ai_means_a_plain_alert_and_no_second_one(self):
        self.motion()
        self.copied()
        self.run_due(delivery.AI_WAIT_SECONDS - 1)
        self.assertEqual(self.sent, [])
        self.run_due(delivery.AI_WAIT_SECONDS)
        self.assertEqual(self.titles(), ["Motion at Upper nest box"])
        self.assertTrue(self.sent[0][1]["picture_path"])
        self.tagged("person")
        self.run_due(200)
        self.assertEqual(len(self.sent), 1)

    def test_with_the_ai_off_it_only_waits_for_the_picture(self):
        self.ai["auto_tag_new_clips"] = False
        self.motion()
        self.run_due(1)
        self.assertEqual(self.sent, [])
        self.copied()
        self.run_due(8)
        self.assertEqual(self.titles(), ["Motion at Upper nest box"])

    def test_a_clip_that_never_reaches_the_library_still_alerts(self):
        self.motion(listed=False)
        self.run_due(30)
        self.assertEqual(self.sent, [])
        self.run_due(90)
        self.assertEqual(self.titles(), ["Motion at Upper nest box"])
        self.assertIsNone(self.sent[0][1]["clip_id"])

    def test_a_waiting_clip_is_copied_at_once(self):
        self.motion()
        self.run_due()
        self.assertEqual(self.clips.get("11")["state"], "queued")

    def test_a_restart_while_sending_does_not_send_again(self):
        self.motion()
        self.tagged("cat")

        async def stopped(*args):
            raise asyncio.CancelledError
        with mock.patch.object(delivery, "_send", stopped):
            with self.assertRaises(asyncio.CancelledError):
                self.run_due()
        self.run_due(100)
        self.assertEqual(self.sent, [])

    def test_the_ai_finishing_in_its_own_thread_sends_the_alert_at_once(self):
        from app.notifications import poller

        async def scene():
            delivery.start(self.clips)
            try:
                self.motion()
                delivery.wake()
                await asyncio.sleep(0.2)
                self.assertEqual(self.sent, [])
                self.tagged("fox")
                at = self.clips.get("11")["timestamp"]
                await asyncio.to_thread(poller.clip_tagged, HOUSE, at, ["fox"])
                await asyncio.sleep(0.5)
            finally:
                await delivery.stop()
        asyncio.run(scene())
        self.assertEqual(self.titles(), ["Fox at Upper nest box"])

    def test_old_news_is_not_sent(self):
        self.motion(ago=2 * 3600)
        self.tagged("person")
        self.run_due()
        self.assertEqual((self.sent, self.why(self.ann)), ([], ["too_old"]))


class BurstTests(Base):
    def test_a_burst_is_one_alert_until_something_more_important(self):
        self.motion("1", ago=200)
        self.motion("2", ago=140)
        self.motion("3", ago=80)
        for clip, tag in (("1", "cat"), ("2", "hedgehog"), ("3", "person")):
            self.tagged(tag, clip_id=clip)
        self.run_due()
        self.assertEqual(self.titles(), ["Cat at Upper nest box", "Person at Upper nest box"])
        self.motion("4", ago=10)
        self.tagged("person", clip_id="4")
        self.run_due()
        self.assertEqual(len(self.sent), 2)

    def test_other_cameras_and_later_clips_are_separate(self):
        self.motion("1", ago=400)
        self.motion("2", ago=270, camera="House")
        self.motion("3", ago=60)
        for clip in "123":
            self.tagged("cat", clip_id=clip)
        self.run_due()
        self.assertEqual(len(self.sent), 3)

    def test_an_alert_that_failed_does_not_silence_the_next(self):
        async def broken(alert, user):
            raise RuntimeError("no route")
        channels.register("test", "Test", broken, lambda: True, default_on=True)
        self.motion("1", ago=60)
        self.tagged("cat", clip_id="1")
        self.run_due()
        self.assertEqual(self.why(self.ann), ["failed"])
        self.assertEqual(state.failures(self.ann)["test"]["detail"], "no route")

        async def works(alert, user):
            self.sent.append((user["name"], alert))
        channels.register("test", "Test", works, lambda: True, default_on=True)
        self.motion("2", ago=10)
        self.tagged("cat", clip_id="2")
        self.run_due()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(state.failures(self.ann), {})


class PersonTests(Base):
    def test_each_person_is_asked_separately(self):
        self.person("Ben", about="chosen", subjects=["hedgehog"])
        cat = self.person("Cat", about="chosen", subjects=["person"])
        off = self.person("Off", enabled=False)
        mute = self.person("Mute", muted_cameras=[HOUSE])
        self.motion()
        self.tagged("night", "hedgehog")
        self.run_due()
        self.assertEqual(sorted(n for n, _a in self.sent), ["Ann", "Ben"])
        self.assertEqual([self.why(u) for u in (cat, off, mute)],
                         [["not_chosen"], ["off"], ["camera_off"]])

    def test_the_title_names_what_the_person_asked_about(self):
        self.person("Ben", about="chosen", subjects=["animal"])
        self.motion()
        self.tagged("person", "fox")
        self.run_due()
        self.assertEqual(self.titles("Ann"), ["Person at Upper nest box"])
        self.assertEqual(self.titles("Ben"), ["Fox at Upper nest box"])

    def test_chosen_things_wait_longer_and_are_never_guessed(self):
        ben = self.person("Ben", about="chosen", subjects=["person"])
        self.person("Eve", about="chosen", subjects=["person"], unsure=True)
        self.motion()
        self.assertTrue(self.run_due(100))
        self.assertEqual((self.titles("Ben"), self.titles("Eve")),
                         ([], ["Motion at Upper nest box"]))
        self.copied()
        self.tagged("person")
        self.run_due(400)
        self.assertEqual(self.titles("Ben"), ["Person at Upper nest box"])
        self.motion("12", ago=1)
        self.run_due(delivery.AI_LATEST_SECONDS + 1)
        self.assertEqual(self.why(ben)[0], "not_checked")

    def test_quiet_hours_are_each_persons_own(self):
        hour = datetime.fromtimestamp(self.now)
        window = {"enabled": True, "start": f"{hour:%H}:00",
                  "end": f"{(hour.hour + 1) % 24:02d}:00"}
        ben = self.person("Ben", quiet_hours=window)
        self.motion()
        self.tagged("person")
        self.run_due()
        self.assertEqual((self.titles("Ben"), len(self.titles("Ann"))), ([], 1))
        self.assertEqual(self.why(ben), ["quiet_hours"])

    def test_disabled_accounts_get_nothing(self):
        ben = self.person("Ben")
        accounts.update_user(ben, {"disabled": True})
        self.motion()
        self.tagged("person")
        self.run_due()
        self.assertEqual(self.titles("Ben"), [])

    def test_battery_and_arming_and_events_from_elsewhere(self):
        from app.notifications import poller
        self.person("Ben", armed=False)
        for kind in ("armed", "low_battery", "health"):
            asyncio.run(poller.record_event("House", kind, kind))
        self.run_due()
        self.assertEqual(sorted(self.titles("Ann")), ["armed", "health", "low_battery"])
        self.assertEqual(self.titles("Ben"), ["low_battery"])

    def test_problems_with_the_server_go_to_admins_only(self):
        from app.health import probes
        from app.notifications import poller
        ben = self.person("Ben")
        poller.health_event({"id": "a:1", "key": "a", "state": "open", "since": "",
                             "title": "The AI server is down", "message": "Since 9 AM."})
        self.run_due()
        self.assertEqual(self.titles("Ann"), ["The AI server is down"])
        self.assertEqual(self.titles("Ben"), [])
        self.assertTrue(self.sent[0][1]["url"].endswith("/#/settings/health"))
        self.assertEqual(state.recent_events(5, ben), [])
        self.assertEqual(len(state.recent_events(5, self.ann, admin=True)), 1)
        last = probes.last_alert(state.load()["events"])
        self.assertEqual((last["title"], last["sent"]), ("The AI server is down", True))

    def test_home_assistant_is_used_once_a_device_is_picked(self):
        from app import homeassistant
        from app.homeassistant import store as ha
        sent = []

        async def send(alert, user):
            sent.append(alert["title"])
        channels.register("homeassistant", "Home Assistant", send, lambda: True,
                          ready=homeassistant.has_device, default_on=True)
        self.motion()
        self.tagged("cat")
        self.run_due()
        self.assertEqual(sent, [])
        ha.set_services(self.ann, ["mobile_app_ann"])
        self.motion("12", ago=2, camera="Porch")
        self.copied("12")
        self.tagged("person", clip_id="12")
        self.run_due()
        self.assertEqual(sent, ["Person at Porch"])

    def test_one_broken_channel_does_not_stop_the_others(self):
        async def broken(alert, user):
            alert.clear()
            raise RuntimeError("down")
        channels.register("bad", "Bad", broken, lambda: True, default_on=True)
        channels.register("gone", "Gone", broken, lambda: False, default_on=True)
        self.motion()
        self.tagged("cat")
        self.run_due()
        self.assertEqual(self.titles(), ["Cat at Upper nest box"])
        self.assertEqual(state.load()["events"][0]["people"][self.ann], {
            "status": "sent", "channels": {"bad": "failed", "test": "sent"}})
        self.assertEqual(list(state.failures(self.ann)), ["bad"])

    def test_nobody_sees_what_happened_for_someone_else(self):
        ben = self.person("Ben", muted_cameras=[HOUSE])
        self.motion()
        self.tagged("cat")
        self.run_due()
        shown = state.recent_events(5, ben)[0]
        self.assertNotIn(self.ann, json.dumps(shown))
        self.assertEqual((shown["notified"], shown["suppress_reason"]), (False, "camera_off"))


class UpgradeTests(Base):
    def test_the_old_shared_settings_are_where_everyone_starts(self):
        with open(settings_store.SETTINGS_FILE, "w") as fh:
            json.dump({"notifications": {
                "enabled": True, "topic": "home-blink",
                "events": {"motion": False, "vehicle": False, "armed": False},
                "quiet_hours": {"enabled": True, "start": "22:00"}}}, fh)
        mine = people.get_settings(self.ann)
        self.assertEqual((mine["about"], mine["subjects"], mine["armed"], mine["low_battery"]),
                         ("chosen", ["person"], False, True))
        self.assertEqual(mine["quiet_hours"],
                         {"enabled": True, "start": "22:00", "end": "06:30"})

    def test_choices_are_checked_and_private(self):
        for bad in ({}, {"about": "all"}, {"subjects": "cat"}, {"subjects": ["<b>"]},
                    {"muted_cameras": [1]}, {"quiet_hours": {"start": "25:00"}},
                    {"channels": {"nope": True}}, {"enabled": "yes"}, {"phone": {}}):
            with self.assertRaises(ValueError, msg=bad):
                people.update_settings(self.ann, bad)
        people.update_settings(self.ann, {"subjects": ["Cat ", "cat"]})
        self.assertEqual(people.get_settings(self.ann)["subjects"], ["cat"])
        self.assertEqual(os.stat(people._path()).st_mode & 0o777, 0o600)

    def test_a_damaged_file_is_set_aside(self):
        people.update_settings(self.ann, {"armed": False})
        with open(people._path(), "w") as fh:
            fh.write("{")
        self.assertTrue(people.get_settings(self.ann)["armed"])
        self.assertTrue(os.path.exists(people._path() + ".corrupt"))

    def test_events_from_the_older_version_are_left_alone(self):
        with open(state.STATE_FILE, "w") as fh:
            json.dump({"events": [{"id": "a", "type": "motion", "camera": "House",
                                   "notified": True, "suppress_reason": None}]}, fh)
        self.assertFalse(self.run_due())
        self.assertTrue(state.recent_events(5, self.ann)[0]["notified"])


if __name__ == "__main__":
    unittest.main()
