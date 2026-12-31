"""Links to one alert picture each, for the Home Assistant phone app.

The app downloads an alert's picture itself, from the address in the
alert, and can't sign in to this server. So the link carries its own
permission: which file, until when, and a signature over both. It opens
that one picture for LINK_SECONDS and nothing else. The address is
outside /api, which is why the sign-in check lets it through, and the
permission is in the query, which the access log leaves out.
"""

import base64
import hashlib
import hmac
import json
import os
import time

from . import store

PATH = "/alert-picture.jpg"
# Long enough for a phone that was out of signal; short enough that an old
# alert doesn't stay a way in.
LINK_SECONDS = 3600
TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def _root() -> str:
    return os.path.realpath(os.environ.get("DATA_DIR", "/data"))


def _inside(path: str) -> str | None:
    """The real path, if it is a picture in the data folder."""
    real = os.path.realpath(path)
    if (not real.startswith(_root() + os.sep)
            or os.path.splitext(real)[1].lower() not in TYPES
            or not os.path.isfile(real)):
        return None
    return real


def _sign(data: str) -> str:
    return hmac.new(store.link_key(), data.encode(), hashlib.sha256).hexdigest()


def link(path: str | None, now: float | None = None) -> str | None:
    """The full address for a picture, or None when there can't be one."""
    base = store.get_settings()["app_url"]
    real = _inside(path) if path and base else None
    if real is None:
        return None
    until = int((time.time() if now is None else now) + LINK_SECONDS)
    data = base64.urlsafe_b64encode(json.dumps(
        [os.path.relpath(real, _root()), until]).encode()).decode().rstrip("=")
    return f"{base}{PATH}?key={data}.{_sign(data)}"


def open_link(key: str, now: float | None = None) -> str | None:
    """The file a link gives access to, or None."""
    data, _, signature = str(key or "").partition(".")
    if not hmac.compare_digest(_sign(data).encode(), signature.encode()):
        return None
    try:
        path, until = json.loads(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)))
    except (ValueError, TypeError):
        return None
    if (time.time() if now is None else now) > until:
        return None
    return _inside(os.path.join(_root(), path))
