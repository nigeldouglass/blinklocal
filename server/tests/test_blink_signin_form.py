"""Signing in to Blink from the app: the email and password are typed on
Home, are used once and are never written down. blinkpy is stubbed."""

import asyncio
import glob
import logging
import os
import shutil
import tempfile
import unittest

from blinkpy.auth import BlinkTwoFARequiredError

from app import blink_client, config
from app.account import blink_status

GOOD = ("sam@example.com", "a-made-up-password")
WRONG = ("sam@example.com", "a-wrong-password")


class FakeAuth:
    def __init__(self, login_data=None, **_):
        self.data = dict(login_data or {})

    async def complete_2fa_login(self, code):
        return code == "123456"


class FakeBlink:
    """Signs in with GOOD, asks for a code when told to, else refuses."""
    code = False
    refusal = 401
    made = 0

    def __init__(self):
        FakeBlink.made += 1
        self.auth = FakeAuth()
        self.cameras, self.sync = {}, {}
        self.asked = False

    async def start(self):
        if self.auth.data.get("password") != GOOD[1]:
            logging.getLogger("blinkpy.api").error("OAuth signin failed: status=%s", self.refusal)
            return False
        if FakeBlink.code and not self.asked:
            self.asked = True
            raise BlinkTwoFARequiredError
        return True

    async def save(self, path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"username": "%s"}' % self.auth.data["username"])


class TestSignInForm(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="blink-form-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for where, name, value in (
                (config, "DATA_DIR", self.tmp),
                (config, "TOKEN_FILE", os.path.join(self.tmp, "blink_tokens.json")),
                (config, "BLINK_EMAIL", ""), (config, "BLINK_PASSWORD", ""),
                (blink_client, "Blink", FakeBlink), (blink_client, "Auth", FakeAuth),
                (FakeBlink, "code", False), (FakeBlink, "refusal", 401)):
            self.addCleanup(setattr, where, name, getattr(where, name))
            setattr(where, name, value)
        old = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = self.tmp
        self.addCleanup(lambda: os.environ.__setitem__("DATA_DIR", old) if old
                        else os.environ.pop("DATA_DIR", None))
        self.addCleanup(blink_status.note_attempt)
        blink_status.note_attempt()
        self.session = blink_client.BlinkSession()

    def relogin(self, **more):
        return asyncio.run(blink_status.relogin(self.session, **more))

    def test_status_says_when_somebody_has_to_type_them(self):
        self.assertTrue(blink_status.status(self.session)["details_needed"])
        config.BLINK_EMAIL, config.BLINK_PASSWORD = GOOD
        self.assertFalse(blink_status.status(self.session)["details_needed"])

    def test_nothing_to_sign_in_with_keeps_the_saved_sign_in(self):
        with open(config.TOKEN_FILE, "w", encoding="utf-8") as fh:
            fh.write("{}")
        with self.assertRaises(blink_status.DetailsNeeded):
            self.relogin()
        self.assertTrue(os.path.exists(config.TOKEN_FILE))

    def test_signs_in_and_keeps_no_password(self):
        with self.assertLogs(level="INFO") as logs:
            self.assertTrue(self.relogin(details=GOOD)["ok"])
        self.assertIsNone(self.session._typed)
        self.assertEqual(self.session.email, GOOD[0])
        self.assertNotIn(GOOD[1], "\n".join(logs.output))
        for path in glob.glob(self.tmp + "/**", recursive=True):
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as fh:
                    self.assertNotIn(GOOD[1], fh.read(), path)

    def test_refused_details_wait_but_corrected_ones_go_straight_in(self):
        got = self.relogin(details=WRONG)["status"]
        self.assertTrue(got["credentials_rejected"])
        self.assertEqual(got["error"], "Blink refused the email or password. "
                                       "Check them and try again.")
        with self.assertRaises(ValueError):
            self.relogin(details=WRONG)
        self.assertTrue(self.relogin(details=GOOD)["ok"])
        self.assertFalse(self.session.credentials_rejected)

    def test_blinks_limit_holds_whatever_is_typed(self):
        FakeBlink.refusal = 429
        self.relogin(details=WRONG)
        with self.assertRaises(ValueError):
            self.relogin(details=GOOD)

    def test_code_then_signed_in(self):
        FakeBlink.code = True
        self.assertTrue(self.relogin(details=GOOD)["status"]["pending_otp"])
        self.assertFalse(self.relogin(otp="000000")["ok"])
        self.assertTrue(self.relogin(otp="123456")["ok"])
        self.assertIsNone(self.session._typed)

    def test_another_code_starts_again_with_the_same_details(self):
        FakeBlink.code = True
        self.relogin(details=GOOD)
        made = FakeBlink.made
        with self.assertRaises(ValueError):       # just sent one
            self.relogin(new_code=True)
        blink_status.note_attempt()
        self.assertTrue(self.relogin(new_code=True)["status"]["pending_otp"])
        self.assertEqual(FakeBlink.made, made + 1)
        self.assertTrue(self.relogin(otp="123456")["ok"])


if __name__ == "__main__":
    unittest.main()
