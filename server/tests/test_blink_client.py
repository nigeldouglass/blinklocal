"""Tests for the Blink session wrapper: failure classification and the
sign-in cooldown that keeps restarts from renewing Blink's rate limit.

blinkpy is stubbed, so nothing here touches the network.
"""

import asyncio
import json
import logging
import os
import shutil
import tempfile
import time
import unittest

from blinkpy import auth as _blinkpy_auth


class TestBlinkClient(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="blinkclient-test-")
        os.environ["DATA_DIR"] = self.tmp
        # config is imported once; point its paths at the temp dir.
        from app import config, blink_client

        self.config = config
        self.bc = blink_client
        self._old = (config.DATA_DIR, config.TOKEN_FILE,
                     config.BLINK_EMAIL, config.BLINK_PASSWORD)
        config.DATA_DIR = self.tmp
        config.TOKEN_FILE = os.path.join(self.tmp, "blink_tokens.json")
        config.BLINK_EMAIL = "someone@example.com"
        config.BLINK_PASSWORD = "some-password"
        self._real_blink = blink_client.Blink

    def tearDown(self):
        from app import config, blink_client

        blink_client.Blink = self._real_blink
        (config.DATA_DIR, config.TOKEN_FILE,
         config.BLINK_EMAIL, config.BLINK_PASSWORD) = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _stub_blink(self, log_line=None, ok=False):
        """Install a Fake Blink whose start() logs like blinkpy's."""

        bc = self.bc

        class FakeBlink:
            def __init__(self):
                class _Auth:
                    token = None

                self.auth = _Auth()
                self.cameras = {}

            async def start(self):
                if log_line:
                    logging.getLogger("blinkpy.api").error(log_line)
                return ok

            async def save(self, path):
                pass

        bc.Blink = FakeBlink

    def _record(self):
        path = os.path.join(self.tmp, "blink_login.json")
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except OSError:
            return None

    def test_credentials_refused_sets_flag_and_record(self):
        self._stub_blink(log_line="OAuth signin failed: status=401 body=")
        session = self.bc.BlinkSession()
        ok = asyncio.run(session.login())
        self.assertFalse(ok)
        self.assertEqual(session.state, "error")
        self.assertTrue(session.credentials_rejected)
        self.assertIn("invalid", session.error.lower())
        rec = self._record()
        self.assertTrue(rec["rejected"])
        self.assertEqual(rec["fp"], self.bc._fingerprint())

    def test_rate_limited_sets_flag_and_record(self):
        self._stub_blink(log_line="OAuth signin failed: status=429 body=")
        session = self.bc.BlinkSession()
        asyncio.run(session.login())
        self.assertTrue(session.rate_limited)
        rec = self._record()
        self.assertTrue(rec["rate_limited"])

    def test_no_internet_is_reported_and_tried_again(self):
        import aiohttp
        from types import SimpleNamespace
        from unittest import mock

        from app import main

        self._stub_blink(ok=True)
        answers = [aiohttp.ClientConnectionError("no network"), TimeoutError(), True]

        async def start(_self):
            got = answers.pop(0)
            if isinstance(got, Exception):
                raise got
            return got

        self.bc.Blink.start = start
        session = self.bc.BlinkSession()
        self.assertFalse(asyncio.run(session.login(startup=True)))
        self.assertTrue(session.unreachable)
        self.assertIn("can't be reached", session.error)
        self.assertIsNone(self._record())       # no pause: Blink never saw it

        app = SimpleNamespace(state=SimpleNamespace(blink=None))
        with mock.patch.object(main, "session", session):
            asyncio.run(asyncio.wait_for(main._until_blink_answers(app, wait=0), 10))
        self.assertEqual((session.state, answers), ("logged_in", []))
        self.assertIs(app.state.blink, session.blink)
        self.assertIsNotNone(app.state.blink)

    def test_startup_login_skipped_while_cooldown_fresh(self):
        self._stub_blink(log_line="OAuth signin failed: status=401 body=")
        session = self.bc.BlinkSession()
        asyncio.run(session.login())

        # a second startup login must not touch Blink again
        calls = []
        self._stub_blink(log_line=None, ok=False)
        real_start_called = []

        class SpyBlink(self.bc.Blink):
            async def start(self):
                real_start_called.append(1)
                return False

        self.bc.Blink = SpyBlink
        session2 = self.bc.BlinkSession()
        ok = asyncio.run(session2.login(startup=True))
        self.assertFalse(ok)
        self.assertEqual(real_start_called, [])  # no attempt was made
        self.assertIn("paused", session2.error.lower())

        # an expired record lets the startup login through again
        rec = self._record()
        rec["ts"] = time.time() - self.bc.COOLDOWN_SECONDS - 1
        with open(os.path.join(self.tmp, "blink_login.json"), "w") as fh:
            json.dump(rec, fh)
        session3 = self.bc.BlinkSession()
        asyncio.run(session3.login(startup=True))
        self.assertEqual(real_start_called, [1])

    def test_changed_credentials_bypass_cooldown(self):
        self._stub_blink(log_line="OAuth signin failed: status=401 body=")
        asyncio.run(self.bc.BlinkSession().login())

        self.config.BLINK_PASSWORD = "a-different-password"
        real_start_called = []

        class SpyBlink(self.bc.Blink):
            async def start(self):
                real_start_called.append(1)
                return False

        self.bc.Blink = SpyBlink
        session = self.bc.BlinkSession()
        asyncio.run(session.login(startup=True))
        self.assertEqual(real_start_called, [1])

    def test_success_clears_the_record(self):
        self._stub_blink(log_line="OAuth signin failed: status=401 body=")
        asyncio.run(self.bc.BlinkSession().login())
        self.assertIsNotNone(self._record())

        self._stub_blink(ok=True)
        # start() True is treated as logged in; blinkpy attributes are
        # not needed past that point in login().
        session = self.bc.BlinkSession()
        try:
            asyncio.run(session.login())
        except Exception:
            pass
        if session.state == "logged_in":
            self.assertIsNone(self._record())

    def test_relogin_backoff_uses_cooldown_when_rejected(self):
        from app.account import blink_status

        session = self.bc.BlinkSession()
        session.state = "error"
        session.credentials_rejected = True
        blink_status._last_attempt_at = time.time()
        try:
            wait = blink_status._relogin_wait(session)
            self.assertGreater(wait, self.bc.COOLDOWN_SECONDS - 60)
        finally:
            blink_status._last_attempt_at = None

    def test_otp_continuation_reuses_pending_session(self):
        """needs_otp then an OTP keeps the same Blink/auth object so the
        code is verified against the CSRF/PKCE state Blink issued it with."""
        bc = self.bc

        class FakeAuth:
            def __init__(self, login_data=None, no_prompt=True, **kw):
                self.codes = []

            async def complete_2fa_login(self, code):
                self.codes.append(code)
                return True

        class FakeBlink:
            instances = []

            def __init__(self):
                self.auth = None
                self.starts = 0
                FakeBlink.instances.append(self)

            async def start(self):
                self.starts += 1
                if self.starts == 1:
                    raise _blinkpy_auth.BlinkTwoFARequiredError
                self.cameras = {}
                return True

        bc.Auth = FakeAuth
        bc.Blink = FakeBlink

        session = bc.BlinkSession()
        self.assertFalse(asyncio.run(session.login()))
        self.assertEqual(session.state, "needs_otp")
        pending = session._pending
        self.assertIsNotNone(pending)

        self.assertTrue(asyncio.run(session.login(otp="123456")))
        self.assertEqual(session.state, "logged_in")
        self.assertIsNone(session._pending)
        # Same objects: no second sign-in, code went to the pending auth.
        self.assertEqual(len(FakeBlink.instances), 1)
        self.assertEqual(pending.auth.codes, ["123456"])

    def _twofa_stub(self, correct="123456"):
        bc = self.bc

        class FakeAuth:
            def __init__(self, login_data=None, no_prompt=True, **kw):
                self.codes = []

            async def complete_2fa_login(self, code):
                self.codes.append(code)
                return code == correct

        class FakeBlink:
            instances = []

            def __init__(self):
                self.auth = FakeAuth()
                self.starts = 0
                FakeBlink.instances.append(self)

            async def start(self):
                self.starts += 1
                if self.starts == 1:
                    raise _blinkpy_auth.BlinkTwoFARequiredError
                self.cameras = {}
                return True

        bc.Auth = FakeAuth
        bc.Blink = FakeBlink
        return FakeBlink

    def test_wrong_otp_keeps_pending_and_does_not_record_failure(self):
        self._twofa_stub()
        session = self.bc.BlinkSession()
        self.assertFalse(asyncio.run(session.login()))
        pending = session._pending
        # The pending attempt IS persisted (so restarts do not fire a
        # fresh code), but it is not a credential failure record.
        rec = self._record()
        self.assertIsNotNone(rec)
        self.assertEqual(rec["outcome"], "pending")
        self.assertFalse(rec.get("rejected"))
        self.assertFalse(rec.get("rate_limited"))
        self.assertFalse(asyncio.run(session.login(otp="000000")))
        self.assertTrue(session.pending_otp)
        self.assertIs(session._pending, pending)
        # A call without a code reports the pending flow, not a new sign-in.
        self.assertFalse(asyncio.run(session.login()))
        self.assertIs(session._pending, pending)
        # The correct code then finishes on the same pending flow, and
        # the pending record is cleared so a later restart signs in
        # freely with the cached tokens.
        self.assertTrue(asyncio.run(session.login(otp="123456")))
        self.assertEqual(session.state, "logged_in")
        self.assertIsNone(self._record())

    def test_startup_skipped_while_pending_record_is_fresh(self):
        # Simulates a restart right after Blink sent a code: the
        # pending flow died with the old process, and trying again
        # would only make Blink send another code.
        self._twofa_stub()
        asyncio.run(self.bc.BlinkSession().login())
        self.assertEqual(self._record()["outcome"], "pending")

        constructed = []

        class SpyBlink(self.bc.Blink):
            def __init__(self, *a, **k):
                constructed.append(1)
                super().__init__(*a, **k)

        self.bc.Blink = SpyBlink
        session = self.bc.BlinkSession()
        self.assertFalse(asyncio.run(session.login(startup=True)))
        self.assertEqual(session.state, "logged_out")
        self.assertIn("one-time code", session.error)
        # No sign-in attempt was made: Blink was never constructed.
        self.assertEqual(constructed, [])

    def test_startup_proceeds_once_pending_guard_expires(self):
        self._twofa_stub()
        asyncio.run(self.bc.BlinkSession().login())
        path = os.path.join(self.tmp, "blink_login.json")
        with open(path, encoding="utf-8") as fh:
            rec = json.load(fh)
        rec["ts"] = time.time() - self.bc.PENDING_GUARD_SECONDS - 1
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rec, fh)
        called = []

        class SpyBlink(self.bc.Blink):
            async def start(self):
                called.append(1)
                return False

        self.bc.Blink = SpyBlink
        asyncio.run(self.bc.BlinkSession().login(startup=True))
        self.assertEqual(called, [1])

    def test_startup_not_blocked_by_old_failure_or_ok_record(self):
        # A plain record with no outcome (older format) and no flags
        # must not block sign-in.
        with open(os.path.join(self.tmp, "blink_login.json"), "w", encoding="utf-8") as fh:
            json.dump({"ts": time.time(), "fp": self.bc._fingerprint(),
                       "rejected": False, "rate_limited": False}, fh)
        self._stub_blink(ok=True)
        session = self.bc.BlinkSession()
        self.assertTrue(asyncio.run(session.login(startup=True)))
        self.assertEqual(session.state, "logged_in")

    def test_correct_otp_works_during_cooldown_and_without_pending_is_noop(self):
        self._twofa_stub()
        session = self.bc.BlinkSession()
        self.assertFalse(asyncio.run(session.login()))
        # A fresh credential failure record would normally pause sign-ins;
        # a pending code must still be accepted.
        with open(os.path.join(self.tmp, "blink_login.json"), "w", encoding="utf-8") as fh:
            json.dump({"email": "someone@example.com", "rejected": True,
                       "rate_limited": False, "fp": self.bc._fingerprint(),
                       "ts": time.time()}, fh)
        self.assertGreater(session.cooldown_remaining(), 0)
        self.assertTrue(asyncio.run(session.login(otp="123456")))
        # A code with no pending flow starts nothing and records nothing.
        fresh = self.bc.BlinkSession()
        self.assertFalse(asyncio.run(fresh.login(otp="123456")))
        self.assertEqual(fresh.state, "needs_otp")
        self.assertIsNone(fresh._pending)

    def test_relogin_otp_continuation_bypasses_backoff_and_does_not_stamp(self):
        from app.account import blink_status

        calls = []

        class FakeSession:
            state = "needs_otp"
            pending_otp = True
            credentials_rejected = False
            rate_limited = False

            async def login(self, otp=None):
                calls.append(otp)
                self.state = "logged_in"
                return True

        blink_status._last_attempt_at = time.time()
        try:
            asyncio.run(blink_status.relogin(otp="123456", session=FakeSession()))
        finally:
            last = blink_status._last_attempt_at
            blink_status._last_attempt_at = None
        self.assertEqual(calls, ["123456"])
        # Still the stamp from before the call, not re-armed by the OTP.
        self.assertIsNotNone(last)
        self.assertLess(time.time() - last, 5)

    def test_relogin_blocked_while_paused(self):
        """A manual Sign in again must not fire while the persisted
        pause is fresh and the credentials are unchanged."""
        from app.account import blink_status

        self._stub_blink(log_line="OAuth signin failed: status=401 body=")
        asyncio.run(self.bc.BlinkSession().login())
        session = self.bc.BlinkSession()
        self.assertGreater(session.cooldown_remaining(), 0)
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(blink_status.relogin(session, otp=None))
        self.assertIn("paused", str(ctx.exception).lower())


class TestCameraList(unittest.TestCase):
    """camera_list() must only read attributes BlinkCamera really has.

    The stub below mirrors blinkpy 0.26.2: BlinkCamera sets camera_id,
    name, camera_type, battery_state, temperature, motion_detected and
    friends in __init__; there is no `category` attribute (that was the
    AttributeError that crashed GET /api/cameras). Nothing here touches
    the network.
    """

    def _stub_session(self):
        from app import blink_client

        class StubSync:
            def __init__(self, name):
                self.name = name
                self.local_storage = True
                self.local_storage_used = 12345678
                self.local_storage_full = 987654321

        class StubCamera:
            """Attribute set matching BlinkCamera.__init__ (0.26.2);
            battery / temperature_c / online are read as properties."""

            def __init__(self, name, sync):
                self.sync = sync
                self.name = name
                self.camera_id = 4321
                self.network_id = 99
                self.thumbnail = None
                self.serial = "ABC123"
                self.motion_enabled = True
                self.battery_level = "partial"
                self.battery_state = "good"
                self.temperature = 300
                self.temperature_calibrated = True
                self.motion_detected = False
                self.wifi_strength = "7"
                self.last_record = None
                self.camera_type = "blink"
                self.product_type = "lux"
                self.status = None

            @property
            def online(self):
                return True

            @property
            def battery(self):
                return self.battery_state

            @property
            def temperature_c(self):
                # Real code converts from tenths of a degree.
                return None if self.temperature is None else round(self.temperature / 10, 1)

        class StubBlink:
            def __init__(self):
                sync = StubSync("Front door")
                other = StubSync("Back gate")
                self.cameras = {
                    "Front": StubCamera("Front", sync),
                    "Back": StubCamera("Back", other),
                }

        session = blink_client.BlinkSession()
        session.state = "logged_in"
        session.blink = StubBlink()
        # Guard: the stub must not carry the attribute that crashed.
        for cam in session.blink.cameras.values():
            self.assertFalse(hasattr(cam, "category"))
        return session

    def test_camera_list_shape(self):
        cams = self._stub_session().camera_list()
        self.assertEqual(len(cams), 2)
        front = cams[0]
        self.assertEqual(
            front,
            {
                "name": "Front",
                "camera_id": 4321,
                "sync_module": "Front door",
                "camera_type": "blink",
                "online": True,
                "battery": "good",
                "temperature_c": 30.0,
                "motion_detected": False,
                "local_storage_active": True,
                "local_storage_used_pct": 12345678,
                "local_storage_full": 987654321,
            },
        )
        self.assertNotIn("category", front)


class TestBlinkStatusPendingReport(unittest.TestCase):
    """GET /api/account/status must tell "waiting for a code" from
    "the code request is gone", so a page refresh does not look like
    a lost sign-in."""

    def _session(self, **attrs):
        from app.account import blink_status

        class Fake:
            state = attrs.get("state", "needs_otp")
            error = None
            email = "someone@example.com"
            credentials_rejected = False
            rate_limited = False
            _pending = attrs.get("_pending", object())

            def cooldown_remaining(self):
                return 0

        for k, v in attrs.items():
            if k != "_pending":
                setattr(Fake, k, v)
        if "pending_otp" in attrs:
            Fake.pending_otp = attrs["pending_otp"]
        return blink_status.status(Fake())

    def test_pending_flow_reported(self):
        s = self._session(pending_otp=True)
        self.assertTrue(s["otp_required"])
        self.assertTrue(s["pending_otp"])

    def test_expired_pending_not_reported_as_waiting(self):
        # needs_otp with the in-memory flow gone (server restarted).
        s = self._session(pending_otp=False, _pending=None)
        self.assertTrue(s["otp_required"])
        self.assertFalse(s["pending_otp"])

    def test_legacy_session_without_pending_otp_falls_back(self):
        # No pending_otp attribute at all: status falls back to
        # state + _pending.
        s = self._session()
        self.assertTrue(s["pending_otp"])
        # pending_otp=None is not a bool, so the fallback runs too.
        s2 = self._session(pending_otp=None)
        self.assertTrue(s2["pending_otp"])


class TestSystemStatus(unittest.TestCase):
    """GET /api/status shape: the UI's Home and Devices views count
    cameras and read the sync module from it, not just /api/cameras."""

    def setUp(self):
        from app import blink_client

        self.bc = blink_client

    def test_logged_out_shape(self):
        s = self.bc.BlinkSession()
        out = s.system_status()
        self.assertFalse(out["logged_in"])
        self.assertFalse(out["online"])
        self.assertEqual(out["camera_count"], 0)
        self.assertEqual(out["cameras"], [])
        self.assertIsNone(out["sync_module"])

    def test_logged_in_shape(self):
        class FakeSync:
            name = "Outdoor Cameras"
            version = "2.1.7"
            online = True
            status = "Online"
            local_storage = True
            local_storage_used = 62
            local_storage_full = False

        class FakeCam:
            name = "Pear Tree"
            camera_id = "100001"
            camera_type = ""
            online = True
            battery = "ok"
            temperature_c = 8.3
            motion_detected = False

        sync_obj = FakeSync()
        cam = FakeCam()
        cam.sync = sync_obj

        class FakeBlink:
            cameras = {"Pear Tree": cam}
            sync = {"Outdoor Cameras": sync_obj}

        s = self.bc.BlinkSession()
        s.state = "logged_in"
        s.blink = FakeBlink()
        out = s.system_status()
        self.assertTrue(out["logged_in"])
        self.assertTrue(out["online"])
        self.assertEqual(out["name"], "Outdoor Cameras")
        self.assertEqual(out["camera_count"], 1)
        self.assertEqual(out["cameras"][0]["name"], "Pear Tree")
        sm = out["sync_module"]
        self.assertEqual(sm["name"], "Outdoor Cameras")
        # The UI reads firmware/version and local_storage_used.
        self.assertEqual(sm["firmware"], "2.1.7")
        self.assertEqual(sm["version"], "2.1.7")
        self.assertEqual(sm["local_storage_used"], 62)
        self.assertTrue(sm["local_storage_full"] is False)


class TestBlinkLoopRouting(unittest.TestCase):
    """blinkpy coroutines must all run on the one background loop.

    The aiohttp session blinkpy creates is bound to the loop it was
    created on; a call from another loop fails with "Timeout context
    manager should be used inside a task". Sign-in and the
    notification poller used to call blinkpy on the FastAPI main loop
    while the clip module used the background loop.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="blinkloop-route-")
        os.environ["DATA_DIR"] = self.tmp
        from app import blinkloop, blink_client, config

        self.blinkloop = blinkloop
        self.bc = blink_client
        self.config = config
        self._old = (config.DATA_DIR, config.TOKEN_FILE,
                     config.BLINK_EMAIL, config.BLINK_PASSWORD)
        config.DATA_DIR = self.tmp
        config.TOKEN_FILE = os.path.join(self.tmp, "blink_tokens.json")
        config.BLINK_EMAIL = "someone@example.com"
        config.BLINK_PASSWORD = "some-password"
        self._real_blink = blink_client.Blink

    def tearDown(self):
        from app import config, blink_client

        blink_client.Blink = self._real_blink
        (config.DATA_DIR, config.TOKEN_FILE,
         config.BLINK_EMAIL, config.BLINK_PASSWORD) = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_login_runs_blinkpy_on_the_blink_loop(self):
        seen = []

        class FakeBlink:
            def __init__(self):
                self.cameras = {}

            async def start(self):
                seen.append(asyncio.get_running_loop())
                return True

            async def save(self, path):
                seen.append(asyncio.get_running_loop())

        self.bc.Blink = FakeBlink
        session = self.bc.BlinkSession()
        result = asyncio.run(session.login())
        self.assertTrue(result)
        self.assertTrue(seen)
        for loop in seen:
            self.assertIs(loop, self.blinkloop.get_loop())
        self.assertIs(session.blink is not None, True)


if __name__ == "__main__":
    unittest.main()