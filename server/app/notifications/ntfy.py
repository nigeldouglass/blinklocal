"""The self-hosted ntfy server: sending alerts and managing its accounts.

Uses urllib in a worker thread so the module needs no extra dependency.
An alert is sent to {server}/{topic} with Title / Priority / Tags headers;
its picture, when it has one, is the body of the request, so ntfy keeps a
copy and the picture needs no public address. See https://docs.ntfy.sh.
"""

import asyncio
import base64
import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

from . import settings_store

log = logging.getLogger("notifications.ntfy")

TIMEOUT_SECONDS = 10
# ntfy is told to accept 2 MB (docker-compose.yml). Clip pictures are far
# smaller; anything bigger is left off rather than failing the alert.
MAX_PICTURE = 2_000_000

# ntfy shows these as a small picture before the title.
TAGS_BY_KIND = {"armed": "lock", "low_battery": "battery"}


class NtfyError(Exception):
    """str() is fit to show to a person. status is 0 with no answer."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def auth_header(settings: dict[str, Any] | None = None) -> str | None:
    """An ``Authorization: Basic`` header value, or None when no credentials
    are configured.

    The ntfy service runs with ``NTFY_AUTH_DEFAULT_ACCESS: deny`` and an
    admin user created from NTFY_USER / NTFY_PASSWORD, so publishes need
    HTTP basic auth. The NTFY_USER / NTFY_PASSWORD environment variables
    take precedence; the ntfy_user / ntfy_password settings fields are
    the fallback. Credentials never appear in log output: this function
    builds the header only and callers must not log it.
    """
    settings = settings if settings is not None else settings_store.get_settings()
    user = (
        os.environ.get("NTFY_USER", "").strip()
        or (settings.get("ntfy_user") or "").strip()
    )
    password = (
        os.environ.get("NTFY_PASSWORD", "")
        if os.environ.get("NTFY_USER", "").strip()
        else (settings.get("ntfy_password") or "")
    )
    if not user:
        return None
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def _header(text: str) -> str:
    """Text as an HTTP header, which is ASCII on one line. ntfy decodes
    the RFC 2047 form."""
    if text.isascii() and text.isprintable():
        return text
    return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def _why(status: int, raw: bytes) -> str:
    if status in (401, 403):
        return "The alert service refused this app's sign-in."
    try:
        said = str(json.loads(raw).get("error") or "")
    except (ValueError, AttributeError):
        said = ""
    return f"The alert service answered: {said or status}."


def _call(method: str, path: str, data: bytes | None,
          headers: dict[str, str], settings: dict[str, Any]) -> None:
    """Blocking request with the app's own sign-in. Raises NtfyError."""
    url = f"{settings_store.ntfy_url(settings).rstrip('/')}{path}"
    auth = auth_header(settings)
    req = urllib.request.Request(url=url, data=data, method=method, headers={
        **headers, **({"Authorization": auth} if auth else {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS):
            return
    except urllib.error.HTTPError as exc:
        with exc:
            raise NtfyError(_why(exc.code, exc.read(4096)), exc.code) from None
    except (OSError, ValueError) as exc:  # URLError is an OSError
        reason = getattr(exc, "reason", None) or exc
        log.warning("ntfy did not answer: %s", reason)
        raise NtfyError("The alert service (ntfy) is not answering.") from None


async def admin(method: str, path: str, body: dict) -> None:
    """One call to ntfy's account API, such as POST /v1/users."""
    await asyncio.to_thread(
        _call, method, path, json.dumps(body).encode("utf-8"),
        {"Content-Type": "application/json"}, settings_store.get_settings())


def _picture(path: str | None) -> bytes | None:
    if not path:
        return None
    try:
        if not 0 < os.path.getsize(path) <= MAX_PICTURE:
            return None
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _publish(topic: str, alert: dict[str, Any], settings: dict[str, Any]) -> None:
    text = alert.get("message") or alert["title"]
    headers = {"Title": _header(alert["title"]),
               "Priority": str(alert.get("priority") or 3)}
    if alert.get("url"):
        headers["Click"] = alert["url"]
    if alert.get("thread"):
        # ntfy apps that know sequence ids replace the earlier message.
        # Its documentation lists Android and the web, not the iPhone.
        headers["X-Sequence-ID"] = str(alert["thread"])
    if TAGS_BY_KIND.get(alert.get("kind")):
        headers["Tags"] = TAGS_BY_KIND[alert["kind"]]
    picture = _picture(alert.get("picture_path"))
    if picture is not None:
        try:
            _call("PUT", f"/{topic}", picture,
                  {**headers, "Message": _header(text), "Filename": "clip.jpg"},
                  settings)
            return
        except NtfyError as exc:
            # No room, or pictures are not switched on: the words matter more.
            if not 400 <= exc.status < 500 or exc.status in (401, 403):
                raise
            log.warning("ntfy would not take the picture: %s", exc)
    _call("POST", f"/{topic}", text.encode("utf-8"), headers, settings)


async def publish(topic: str, alert: dict[str, Any]) -> None:
    """Send an alert (see channels.py) to one topic. Raises NtfyError."""
    await asyncio.to_thread(_publish, topic, alert, settings_store.get_settings())
    log.info("ntfy took '%s'", alert["title"])


async def send(alert: dict[str, Any], user: dict[str, Any]) -> None:
    """The ntfy channel: this person's own topic."""
    from . import phones

    phone = phones.get(user["id"])
    if phone is None:
        raise NtfyError("No phone has been set up.")
    if not replaces(user):
        alert = {**alert, "thread": None}
    await publish(phone["topic"], alert)


def replaces(user: dict[str, Any]) -> bool:
    """Only the person knows which phone they have."""
    from . import people
    return people.get_settings(user["id"])["ntfy_updates"]


def available() -> bool:
    return auth_header() is not None


async def reachable() -> bool:
    """Whether the ntfy server answers."""
    try:
        await asyncio.to_thread(_call, "GET", "/v1/health", None, {},
                                settings_store.get_settings())
        return True
    except NtfyError:
        return False
