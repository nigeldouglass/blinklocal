"""ntfy client tests: Basic auth header, precedence and log hygiene.

urlopen is stubbed throughout: no real ntfy or Blink calls.
Run from the server folder:

    python -m unittest tests.notifications.test_ntfy
"""

import asyncio
import base64
import io
import logging
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="blink-ntfy-test-"))

from app.notifications import channels, ntfy  # noqa: E402


class _FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _b64(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


SETTINGS = {
    "ntfy_url": "http://ntfy.test",
    "ntfy_user": "",
    "ntfy_password": "",
}


class AuthHeaderTest(unittest.TestCase):
    def setUp(self):
        for var in ("NTFY_USER", "NTFY_PASSWORD"):
            os.environ.pop(var, None)

    def test_no_credentials_no_header(self):
        self.assertIsNone(ntfy.auth_header(dict(SETTINGS)))

    def test_settings_fallback(self):
        settings = dict(SETTINGS, ntfy_user="blink", ntfy_password="secret1")
        self.assertEqual(ntfy.auth_header(settings), _b64("blink", "secret1"))

    def test_env_wins_over_settings(self):
        os.environ["NTFY_USER"] = "envuser"
        os.environ["NTFY_PASSWORD"] = "envpass"
        settings = dict(SETTINGS, ntfy_user="setuser", ntfy_password="setpass")
        self.assertEqual(ntfy.auth_header(settings), _b64("envuser", "envpass"))

    def test_env_user_with_settings_password(self):
        # NTFY_USER set but NTFY_PASSWORD empty: the env branch applies,
        # so the header carries the env user with the env (empty) password.
        os.environ["NTFY_USER"] = "envuser"
        settings = dict(SETTINGS, ntfy_password="setpass")
        self.assertEqual(ntfy.auth_header(settings), _b64("envuser", ""))


def http_error(status, body=b"{}"):
    return urllib.error.HTTPError("http://ntfy.test", status, "no", {}, io.BytesIO(body))


class PublishTest(unittest.TestCase):
    def setUp(self):
        for var in ("NTFY_USER", "NTFY_PASSWORD"):
            os.environ.pop(var, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.picture = os.path.join(tmp.name, "clip.jpg")
        with open(self.picture, "wb") as fh:
            fh.write(b"jpeg bytes")

    def publish(self, answers=None, settings=SETTINGS, **alert):
        """Send one alert; returns the requests that were made."""
        alert = channels.alert(**{"kind": "motion", "title": "Cat at House",
                                  "message": "A cat.\n6:05 PM", **alert})
        with mock.patch.object(ntfy.urllib.request, "urlopen",
                               side_effect=answers or [_FakeResponse()]) as stub, \
                mock.patch.object(ntfy.settings_store, "get_settings",
                                  return_value=dict(settings)):
            try:
                asyncio.run(ntfy.publish("topic1", alert))
            finally:
                self.made = [c[0][0] for c in stub.call_args_list]
        return self.made

    def test_signs_in(self):
        req, = self.publish(settings=dict(SETTINGS, ntfy_user="blink",
                                          ntfy_password="secret1"))
        self.assertEqual(req.get_header("Authorization"), _b64("blink", "secret1"))
        self.assertEqual(req.full_url, "http://ntfy.test/topic1")
        req, = self.publish()
        self.assertIsNone(req.get_header("Authorization"))

    def test_the_picture_is_the_body_and_the_words_are_headers(self):
        req, = self.publish(picture_path=self.picture, url="http://app/#/clip/1")
        self.assertEqual(req.data, b"jpeg bytes")
        self.assertEqual(req.get_header("Filename"), "clip.jpg")
        self.assertEqual(req.get_header("Click"), "http://app/#/clip/1")
        self.assertEqual(req.get_header("Message"), "=?UTF-8?B?" + base64.b64encode(
            b"A cat.\n6:05 PM").decode() + "?=")

    def test_names_with_accents_can_be_sent(self):
        req, = self.publish(title="Motion at Café \u2013 door")
        self.assertTrue(req.get_header("Title").isascii())

    def test_a_refused_picture_does_not_stop_the_alert(self):
        first, second = self.publish([http_error(413), _FakeResponse()],
                                     picture_path=self.picture)
        self.assertEqual(second.data, b"A cat.\n6:05 PM")
        self.assertIsNone(second.get_header("Filename"))

    def test_only_a_phone_that_can_replace_alerts_is_asked_to(self):
        req, = self.publish()
        self.assertIsNone(req.get_header("X-sequence-id"))
        for on, expected in ((False, None), (True, "abc123")):
            sent = []

            async def publish(topic, alert):
                sent.append(alert["thread"])
            with mock.patch("app.notifications.phones.get", return_value={"topic": "t"}), \
                    mock.patch("app.notifications.people.get_settings",
                               return_value={"ntfy_updates": on}), \
                    mock.patch.object(ntfy, "publish", publish):
                asyncio.run(ntfy.send(channels.alert(title="Cat", thread="abc123"), {"id": "u"}))
            self.assertEqual(sent, [expected])
        req, = self.publish(thread="abc123")
        self.assertEqual(req.get_header("X-sequence-id"), "abc123")

    def test_a_failure_raises_in_plain_words(self):
        for answer, words in ((http_error(401), "refused this app's sign-in"),
                              (urllib.error.URLError("no"), "not answering"),
                              (http_error(500, b'{"error":"disk full"}'), "disk full")):
            with self.assertRaisesRegex(ntfy.NtfyError, words):
                self.publish([answer], picture_path=self.picture)
            self.assertEqual(len(self.made), 1)


class LogHygieneTest(unittest.TestCase):
    def test_credentials_never_logged(self):
        """A failing publish logs the server's error, but never the
        username, password or the base64 token."""
        os.environ["NTFY_USER"] = "blinkuser"
        os.environ["NTFY_PASSWORD"] = "topsecret99"
        boom = urllib.error.URLError("HTTP Error 401: unauthorized")
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger("notifications.ntfy")
        old_level, old_prop = logger.level, logger.propagate
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        logger.addHandler(handler)
        try:
            with mock.patch.object(ntfy.urllib.request, "urlopen",
                                  side_effect=boom):
                with self.assertRaises(ntfy.NtfyError) as caught:
                    asyncio.run(ntfy.publish("t", channels.alert(title="Motion")))
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
            logger.propagate = old_prop

        output = stream.getvalue() + str(caught.exception)
        token = base64.b64encode(b"blinkuser:topsecret99").decode()
        for secret in ("blinkuser", "topsecret99", token, "Authorization"):
            self.assertNotIn(secret, output,
                             f"credential material leaked into logs: {output!r}")


if __name__ == "__main__":
    unittest.main()
