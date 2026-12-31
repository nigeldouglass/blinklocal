"""Does each settings or key file in a backup make sense?

A file that fails is left out, so what the app has now stays. Nothing
here says what a secret is, only that something is wrong with it.
"""

import json
import os
import re
import ssl
import tempfile

from . import layout

MAX_SMALL = 4 * 1024 * 1024
LABELS = {
    "settings.json": "App and alert settings", "arming.json": "Arming schedule",
    "ai/settings.json": "AI settings", "alerts/people.json": "Your alert choices",
    "alerts/watch.json": "Unusual activity", "applehome/settings.json": "Apple Home settings",
    "homeassistant/settings.json": "Home Assistant settings",
    "highlights/settings.json": "Highlights settings",
    "photos/settings.json": "Regular photo settings",
    "autobackup/settings.json": "Automatic backup settings",
    "autobackup/password": "Network drive password",
    "health/settings.json": "System health settings",
    "accounts/users.json": "Accounts", "blink_tokens.json": "Blink sign-in",
    "ai/api_keys.env": "AI keys",
    "applehome/token.json": "Apple Home token",
    "homeassistant/token": "Home Assistant token",
    "homeassistant/link.key": "Home Assistant picture key",
}


def label(name):
    return "Security certificate" if name.startswith("certs/") else LABELS.get(name, name)


def has_admin(data):
    users = data.get("users") if isinstance(data, dict) else None
    return any(isinstance(u, dict) and u.get("role") == "admin" and not u.get("disabled")
               and isinstance(u.get("email"), str) and u.get("id")
               and isinstance(u.get("password"), dict) and u["password"].get("hash")
               and u["password"].get("salt")
               for u in (users if isinstance(users, list) else ()))


def _text(value, most=8192):
    return isinstance(value, str) and 0 < len(value.strip()) <= most


def problem(name, body):
    """What is wrong with one small file, or None."""
    if name.endswith(".json"):
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):
            return "It is damaged."
        if not isinstance(data, dict):
            return "It isn't laid out as expected."
        if name == "accounts/users.json" and not has_admin(data):
            return "It has no admin who can sign in."
        if name == "blink_tokens.json" and not (
                _text(data.get("token")) and _text(data.get("refresh_token"))
                and re.fullmatch(r"[a-z0-9-]+\.immedia-semi\.com", str(data.get("host")))):
            return "The sign-in is incomplete."
        if name == "applehome/token.json" and not re.fullmatch(
                r"[0-9a-f]{64}", str(data.get("sha256"))):
            return "It is incomplete."
        return None
    try:
        text = body.decode("utf-8").strip()
    except UnicodeDecodeError:
        return "It is damaged."
    if name == "ai/api_keys.env":
        lines = [x for x in text.splitlines() if x.strip() and not x.startswith("#")]
        if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S.*", x) for x in lines):
            return "A key in it is incomplete."
    elif name.startswith("homeassistant/") and (not _text(text) or "\n" in text):
        return "It is incomplete."
    return None


def certificates(files):
    """Each certificate must go with its key. They only make sense
    together, so one bad file leaves them all out."""
    if not files:
        return None
    with tempfile.TemporaryDirectory() as folder:       # 0700
        for name, body in files.items():
            with open(os.path.join(folder, os.path.basename(name)), "wb") as f:
                f.write(body)
        for each in ("ca", "server"):
            pem, key = (os.path.join(folder, each + end) for end in (".pem", ".key"))
            if not (os.path.exists(pem) and os.path.exists(key)):
                return "Part of it is missing."
            try:
                ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(
                    pem, key, password=lambda: "")
            except (ssl.SSLError, OSError, ValueError):
                return "The certificate and its key don't match."
    return None


def _kind(value):
    return "number" if isinstance(value, (int, float)) and not isinstance(value, bool) \
        else type(value).__name__


def settle(new, now):
    """Settings from a backup, made safe to use here: a password the
    backup left empty keeps the one set here, and so does any setting
    whose kind doesn't match."""
    if not (isinstance(new, dict) and isinstance(now, dict)):
        return new
    out = {}
    for key, value in new.items():
        here = now.get(key)
        if value == "" and layout.SECRET.search(str(key)) and isinstance(here, str):
            value = here
        elif here is not None and value is not None and _kind(value) != _kind(here):
            value = here
        else:
            value = settle(value, here)
        out[key] = value
    return out
