"""System health: what is a problem, alerts that open and close once,
the readings kept over time, and who sees what."""

import os
import tempfile
import time
import types
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="health-test-"))

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import config
from app.account import auth
from app.clips import index as clips_index
from app.health import checks, events, facts, files, history, monitor, probes
from app.health import router as health_router

NOW = 1_798_700_000            # 31 Dec 2026
MIN, HOUR, DAY = 60, 3600, 86400


def camera(cid="1", name="Porch ", **kw):
    fields = dict(camera_id=cid, name=name, status="done", battery="ok",
                  battery_voltage=165, temperature_c=6.1, wifi_strength=-58,
                  sync_signal_strength=5, version="10.71", last_record=None,
                  battery_check_time=None, sync=types.SimpleNamespace(sync_id=7))
    fields.update(kw)
    return types.SimpleNamespace(**fields)


def session(cams=None, home=None, usb=None, heard=NOW - 60, state="logged_in",
            **sync):
    module = types.SimpleNamespace(**dict(
        dict(sync_id=7, name="Home", status="online", version="4.6",
             local_storage=True, local_storage_status=usb
             if usb is not None else {"usb_storage_used": 48,
                                      "usb_storage_full": False}), **sync))
    cams = [camera()] if cams is None else cams
    client = types.SimpleNamespace(
        homescreen=home, last_refresh=heard, sync={"Home": module},
        cameras={c.name: c for c in cams})
    return types.SimpleNamespace(state=state,
                                 blink=client if state == "logged_in" else None)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (mock.patch.object(config, "DATA_DIR", folder.name),
                      mock.patch.dict(clips_index.last_answer,
                                      {"blink": None, "drive": None}),
                      mock.patch.object(monitor, "_listeners", [])):
            patch.start()
            self.addCleanup(patch.stop)

    def watch(self, sess, **probed):
        w = monitor.HealthMonitor(FastAPI(), None, sess)
        base = {"ai": {"use": "home", "address": "http://10.0.0.2:8080",
                       "auto": True, "answers": True},
                "alerts": {"enabled": True, "answers": True,
                           "address": "http://ntfy", "last": None},
                "tags": {"untagged": 0, "last_tagged": None},
                "library_bytes": 5, "certificate_ends": NOW + 400 * DAY}
        base.update(probed)
        w._probe = lambda: base
        return w

    def titles(self, w, now=NOW):
        return [p["title"] for p in w.report(True, now)["problems"]]


class FactsTests(Base):
    def test_missing_fields_are_none_not_guesses(self):
        bare = types.SimpleNamespace(camera_id=3, name=None)
        got = facts.blink(session([bare], usb={}))
        cam = got["cameras"][0]
        for key in ("online", "battery", "voltage", "wifi", "sync_signal",
                    "temperature_c", "firmware", "battery_checked_at"):
            self.assertIsNone(cam[key], key)
        self.assertIsNone(got["syncs"][0]["drive"]["used_pct"])

    def test_nonsense_is_left_out(self):
        got = facts.blink(session([camera(battery_voltage=0, wifi_strength=0,
                                          temperature_c=900)],
                                  usb={"usb_storage_used": "lots",
                                       "last_backup_completed": "never"}))
        cam = got["cameras"][0]
        self.assertEqual((cam["voltage"], cam["wifi"], cam["temperature_c"]),
                         (None, None, None))
        self.assertIsNone(got["syncs"][0]["drive"]["used_pct"])
        self.assertIsNone(got["syncs"][0]["drive"]["backup_at"])

    def test_units(self):
        cam = facts.blink(session())["cameras"][0]
        self.assertEqual((cam["voltage"], cam["name"]), (1.65, "Porch"))

    def test_sync_module_state_comes_from_the_latest_refresh(self):
        """blinkpy reads sync.status only at sign-in."""
        s = session(home={"sync_modules": [{"id": 7, "status": "offline"}]})
        self.assertFalse(facts.blink(s)["syncs"][0]["online"])
        self.assertFalse(facts.sync_online(s.blink, s.blink.sync["Home"]))


class ProblemTests(Base):
    def test_all_well(self):
        w = self.watch(session())
        w.look(NOW)
        got = w.report(True, NOW)
        self.assertEqual((got["problems"], got["unknown"]), ([], []))

    def test_each_failure_is_named(self):
        w = self.watch(session([camera(status="offline"), camera("2", "Gate", battery="low")],
                               usb={"usb_storage_used": 100, "usb_storage_full": True}),
                       ai={"use": "home", "address": "x", "auto": True, "answers": False},
                       certificate_ends=NOW + 5 * DAY)
        w.look(NOW)
        with mock.patch.object(facts, "disk",
                               lambda p: {"free": 10 ** 9, "total": 10 ** 12}):
            got = self.titles(w)
        for title in ("The Porch camera is offline", "Change the Gate batteries",
                      "The USB drive is full", "The AI server is not answering",
                      "The server's disk is nearly full",
                      "The secure address is about to expire"):
            self.assertIn(title, got)

    def test_silence_makes_the_rest_unknown_not_offline(self):
        w = self.watch(session([camera(status="offline")], heard=NOW - HOUR))
        w.look(NOW)
        got = w.report(True, NOW)
        self.assertEqual([p["key"] for p in got["problems"]], ["blink"])
        self.assertIn("Porch", got["unknown"])

    def test_sync_module_offline_is_one_problem(self):
        w = self.watch(session([camera(status="offline")],
                               home={"sync_modules": [{"id": 7, "status": "offline"}]}))
        w.look(NOW)
        self.assertEqual([p["key"] for p in w.report(True, NOW)["problems"]], ["sync:7"])

    def test_no_status_is_not_offline(self):
        w = self.watch(session([camera(status=None)]))
        w.look(NOW)
        got = w.report(True, NOW)
        self.assertEqual((got["problems"], got["unknown"]), ([], ["Porch"]))

    def test_before_the_first_look_nothing_is_claimed(self):
        got = self.watch(session()).report(True, NOW)
        self.assertTrue(got["checking"])

    def test_the_drive_going_quiet_while_blink_answers(self):
        w = self.watch(session())
        w.look(NOW)
        clips_index.last_answer["drive"] = NOW - HOUR
        self.assertEqual(self.titles(w), ["The USB drive has stopped answering"])


class EventTests(Base):
    """Rounds are a minute apart, as in the app."""

    def run_for(self, w, start, minutes, before=None):
        sent = []
        for i in range(minutes):
            now = start + i * MIN
            w._session.blink.last_refresh = now
            if before:
                before(i)
            sent += w.look(now)
        return sent, start + minutes * MIN

    def test_opens_once_and_closes_once(self):
        heard = []
        monitor.register_listener(heard.append)
        monitor.register_listener(lambda e: 1 / 0)     # must not stop the rest
        cam = camera(status="offline")
        w = self.watch(session([cam]))
        sent, now = self.run_for(w, NOW, 59)
        self.assertEqual(sent, [])
        sent, now = self.run_for(w, now, 200)
        self.assertEqual([(e["key"], e["state"]) for e in sent], [("camera:1", "open")])
        cam.status = "done"
        more, now = self.run_for(w, now, 60)
        self.assertEqual([e["state"] for e in more], ["closed"])
        self.assertEqual(more[0]["id"], sent[0]["id"])
        self.assertEqual([e["state"] for e in heard], ["open", "closed"])
        self.assertEqual(set(heard[0]), {"id", "key", "state", "title", "message", "since"})
        # A new spell is a new problem.
        cam.status = "offline"
        again, _ = self.run_for(w, now, 70)
        self.assertNotEqual(again[0]["id"], sent[0]["id"])

    def test_coming_and_going_sends_nothing(self):
        cam = camera()
        w = self.watch(session([cam]))

        def flap(i):
            cam.status = "offline" if i % 20 < 15 else "done"
        self.assertEqual(self.run_for(w, NOW, 300, flap)[0], [])

    def test_an_open_problem_does_not_flap_closed(self):
        cam = camera(status="offline")
        w = self.watch(session([cam]))
        _, now = self.run_for(w, NOW, 70)

        def flap(i):
            cam.status = "done" if i % 20 < 10 else "offline"
        self.assertEqual(self.run_for(w, now, 200, flap)[0], [])

    def test_a_restart_repeats_nothing(self):
        s = session([camera(status="offline")])
        sent, now = self.run_for(self.watch(s), NOW, 70)
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.run_for(self.watch(s), now, 100)[0], [])

    def test_waking_from_sleep_is_not_an_outage(self):
        w = self.watch(session())
        w.look(NOW)
        self.assertEqual(w.look(NOW + 8 * HOUR), [])
        self.assertEqual(self.run_for(w, NOW + 8 * HOUR + MIN, 120)[0], [])

    def test_blink_silent_for_an_hour(self):
        w, sent = self.watch(session(heard=NOW)), []
        for i in range(120):
            for e in w.look(NOW + i * MIN):
                sent.append((i, e["key"], e["state"]))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1:], ("blink", "open"))
        self.assertAlmostEqual(sent[0][0], 61, delta=1)

    def test_signed_out_closes_no_camera_problem(self):
        s = session([camera(status="offline")])
        w = self.watch(s)
        _, now = self.run_for(w, NOW, 70)
        s.state = "needs_otp"
        sent = [e for i in range(30) for e in w.look(now + i * MIN)]
        self.assertEqual(sent, [])
        self.assertIn("camera:1", w.problems.open_keys())

    def test_a_removed_camera_closes(self):
        s = session([camera(status="offline"), camera("2", "Gate")])
        w = self.watch(s)
        _, now = self.run_for(w, NOW, 70)
        del s.blink.cameras["Porch "]
        self.assertEqual([e["state"] for e in self.run_for(w, now, 30)[0]], ["closed"])

    def test_switched_off_sends_nothing_and_on_tells_once(self):
        monitor.update_settings({"alerts": False})
        cam = camera(status="offline")
        w = self.watch(session([cam]))
        sent, now = self.run_for(w, NOW, 90)
        self.assertEqual(sent, [])
        monitor.update_settings({"alerts": True})
        sent, now = self.run_for(w, now, 30)
        self.assertEqual([e["state"] for e in sent], ["open"])

    def test_damaged_state_file(self):
        files.write(events.FILE, '{"open": [')
        self.assertEqual(events.Problems().open(), [])
        self.assertTrue(os.path.exists(files.path(events.FILE) + ".damaged"))
        files.write(events.FILE, '{"open": {"x": 3}, "waiting": []}')
        self.assertEqual(events.Problems().open(), [])


class HistoryTests(Base):
    def fill(self, volts, temp=lambda d: 5, days=28, step=2):
        h = history.History()
        end = int(time.time())
        h._rows["1"] = [(int(end - days * DAY + d * DAY + k * step * HOUR),
                         volts(d), temp(d), -60, 5)
                        for d in range(days) for k in range(24 // step)]
        return h, end

    def reading(self, **kw):
        return dict(dict(id="1", name="Porch, front", online=True, voltage=1.6,
                         temperature_c=-2.5, wifi=None, sync_signal=4), **kw)

    def test_kept_and_read_back_privately(self):
        h = history.History()
        now = int(time.time())
        self.assertTrue(h.due(now))
        self.assertEqual(h.add([self.reading(), self.reading(id="2", online=False)], now), 1)
        self.assertFalse(h.due(now + 20 * MIN))
        self.assertTrue(h.due(now + 30 * MIN))
        again = history.History()
        self.assertEqual(again._rows, {"1": [(now, 1.6, -2.5, None, 4)]})
        self.assertEqual(again._names["1"], "Porch, front")
        self.assertEqual(os.stat(files.path(history.FILE)).st_mode & 0o777, 0o600)

    def test_damage_costs_only_the_damaged_lines(self):
        h = history.History()
        now = int(time.time())
        for i in range(4):
            h.add([self.reading()], now - (4 - i) * HOUR)
        with open(files.path(history.FILE), "rb") as fh:
            raw = fh.read()
        with open(files.path(history.FILE), "wb") as fh:
            fh.write(raw[:-8] + b"\xff\x00\xfe\nr,1,99999999999,x\n")
        self.assertEqual(len(history.History()._rows["1"]), 3)
        self.assertTrue(os.path.exists(files.path(history.FILE) + ".damaged"))
        self.assertEqual(len(history.History()._rows["1"]), 3)

    def test_old_readings_are_thinned_then_dropped(self):
        h, end = self.fill(lambda d: 1.6, days=400, step=1)
        h.add([self.reading()], end)
        rows = h._rows["1"]
        self.assertGreaterEqual(rows[0][0], end - 366 * DAY)
        recent = [r for r in rows if r[0] > end - 13 * DAY]
        old = [r for r in rows if r[0] < end - 15 * DAY]
        self.assertAlmostEqual(len(recent), 13 * 24, delta=3)
        self.assertAlmostEqual(len(old), 351 * 8, delta=12)
        self.assertLess(os.path.getsize(files.path(history.FILE)), 120_000)

    def test_a_year_keeps_its_extremes(self):
        h, end = self.fill(lambda d: 1.6, lambda d: -9 if d == 100 else 10, days=300)
        got = h.series(366)["cameras"][0]["temperature"]
        self.assertLessEqual(len(got["points"]), history.MAX_POINTS + 4)
        self.assertEqual(min(p[1] for p in got["points"]), -9)
        self.assertEqual(min(r["low"] for r in got["table"]), -9)

    def test_steady_battery_is_not_falling(self):
        h, end = self.fill(lambda d: 1.60 + (0.02 if d % 3 else -0.01))
        self.assertIsNone(h.falling("1", end))

    def test_falling_battery(self):
        h, end = self.fill(lambda d: 1.60 - d * 0.004)
        got = h.falling("1", end)
        self.assertGreater(got["from"] - got["to"], 0.05)

    def test_cold_weather_is_not_a_falling_battery(self):
        h, end = self.fill(lambda d: 1.60 - d * 0.004, lambda d: 12 - d * 0.5)
        self.assertIsNone(h.falling("1", end))

    def test_one_bad_day_or_too_few_days_is_not_enough(self):
        h, end = self.fill(lambda d: 1.40 if d == 27 else 1.6)
        self.assertIsNone(h.falling("1", end))
        h, end = self.fill(lambda d: 1.60 - d * 0.02, days=8)
        self.assertIsNone(h.falling("1", end))

    def test_new_batteries_start_again(self):
        h, end = self.fill(lambda d: 1.60 - d * 0.01 if d < 20 else 1.65)
        self.assertIsNone(h.falling("1", end))


class ProbeTests(Base):
    def test_only_an_address_at_home_is_asked(self):
        from app.ai import store
        base = store.load_settings()
        for change, use in (
                ({"ai_server_url": "http://192.168.1.4:8000"}, "home"),
                ({"ai_server_url": "https://example.com"}, None),
                ({"ai_server_url": ""}, None),
                ({"models": [{"name": "m", "service": "openai"}], "default_model": "m",
                  "ai_server_url": "http://192.168.1.4:8000"}, "online")):
            with mock.patch.object(store, "load_settings", lambda c=change: dict(base, **c)):
                got = probes.ai_settings()
            self.assertEqual(got["use"], use)
            if use != "home":
                self.assertIsNone(got["address"])

    def test_nobody_there(self):
        self.assertIs(probes.ai_answers("http://127.0.0.1:9"), False)

    def test_last_alert_copes_with_other_shapes(self):
        self.assertIsNone(probes.last_alert(None))
        self.assertIsNone(probes.last_alert([3, {}, {"suppress_reason": "quiet_hours"}]))
        got = probes.last_alert([
            {"title": "Old", "time": "2026-12-01T10:00:00+00:00", "notified": True},
            {"title": "New", "time": "2026-12-02T10:00:00+00:00",
             "suppress_reason": "publish_failed: HTTP 500"}])
        self.assertEqual((got["title"], got["sent"]), ("New", False))

    def test_a_missing_alerts_module_is_not_known(self):
        with mock.patch("app.notifications.ntfy.reachable", side_effect=AttributeError), \
                mock.patch("app.notifications.state.load", side_effect=KeyError):
            got = probes.alerts()
        self.assertEqual((got["answers"], got["last"]), (None, None))

    def test_certificate_date(self):
        from app import tls
        self.assertIsNone(probes.certificate_ends())
        tls.ensure_certs(config.DATA_DIR, ips="127.0.0.1", names="")
        self.assertAlmostEqual(probes.certificate_ends() - time.time(), tls.LEAF_DAYS * DAY,
                               delta=HOUR)


class RouterTests(Base):
    def client(self, admin):
        app = FastAPI()
        app.include_router(health_router.create_router())
        w = self.watch(session(heard=time.time()))
        w.look()
        app.state.health = w
        app.dependency_overrides[health_router.is_admin] = lambda: admin

        def check():
            if not admin:
                raise HTTPException(403, "no")
        app.dependency_overrides[auth.require_admin] = check
        return TestClient(app)

    def test_addresses_and_versions_are_for_admins(self):
        text = self.client(False).get("/api/system-health").text
        for secret in ("10.0.0.2", "http://ntfy", "4.6", "10.71", "settings"):
            self.assertNotIn(secret, text)
        text = self.client(True).get("/api/system-health").text
        for shown in ("10.0.0.2", "http://ntfy", "4.6", "10.71", "settings"):
            self.assertIn(shown, text)

    def test_settings(self):
        self.assertEqual(self.client(False).put("/api/system-health/settings",
                                                json={"alerts": False}).status_code, 403)
        c = self.client(True)
        self.assertEqual(c.put("/api/system-health/settings",
                               json={"alerts": "no"}).status_code, 422)
        self.assertEqual(c.put("/api/system-health/settings",
                               json={"alerts": False}).json(), {"alerts": False})
        self.assertFalse(monitor.get_settings()["alerts"])

    def test_home_leaves_out_what_it_already_shows(self):
        c = self.client(True)
        watch = c.app.state.health
        watch.problems._open = {
            k + ":1": {"id": k, "kind": k, "title": k, "since": NOW}
            for k in ("camera", "sync", "drive", "disk", "blink")}
        got = c.get("/api/system-health/problems").json()["problems"]
        self.assertEqual({p["kind"] for p in got}, {"sync", "disk", "blink"})
        self.assertEqual({p["kind"] for p in watch.open_problems(False)}, {"sync", "blink"})

    def test_history_limits(self):
        c = self.client(True)
        self.assertEqual(c.get("/api/system-health/history?days=9999").status_code, 422)
        self.assertEqual(c.get("/api/system-health/history?days=30").status_code, 200)


if __name__ == "__main__":
    unittest.main()
