"""Files for Home Assistant, in data/homeassistant/ (0700).

  settings.json   address, this app's own address, sensors on or off, and
                  which notify services each person picked
  token           the access token, alone in a 0600 file. It is never
                  sent back by the API and never logged.
  link.key        signs the links to alert pictures (see pictures.py)
"""

import json
import logging
import os
import secrets
import tempfile
import threading
from urllib.parse import urlsplit

from ..ai.store import SettingsError, validate_local_url

log = logging.getLogger("homeassistant.store")

DEFAULTS = {"url": "", "app_url": "", "publish": False, "people": {}}
_lock = threading.RLock()


def _dir() -> str:
    return os.path.join(os.environ.get("DATA_DIR", "/data"), "homeassistant")


def _path(name: str) -> str:
    return os.path.join(_dir(), name)


def _write(name: str, text: str) -> None:
    os.makedirs(_dir(), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=_dir(), prefix=".new-")   # 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, _path(name))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _text(name: str) -> str:
    try:
        with open(_path(name), encoding="utf-8") as fh:
            return fh.read().strip()
    except (OSError, UnicodeDecodeError):
        return ""


# ------------------------------------------------------------- settings

def get_settings() -> dict:
    data = {}
    with _lock:
        text = _text("settings.json")
    if text:
        try:
            data = json.loads(text)
        except ValueError:
            log.error("the Home Assistant settings can't be read; using none")
    if not isinstance(data, dict):
        data = {}
    out = {k: data[k] if isinstance(data.get(k), type(v)) else v
           for k, v in DEFAULTS.items()}
    out["people"] = {k: [s for s in v if isinstance(s, str)]
                     for k, v in out["people"].items() if isinstance(v, list)}
    return out


def token() -> str:
    return _text("token")


def configured() -> bool:
    return bool(get_settings()["url"] and token())


def _origin(value, what: str) -> str:
    """scheme://host:port, on the home network. A pasted page address
    loses its path."""
    if not str(value or "").strip():
        return ""
    try:
        good = validate_local_url(value, what)
    except SettingsError as exc:
        text = str(exc)
        if "local-only" in text:
            text = (f"{what} must be on your home network: an address such as "
                    "192.168.1.20, or a name ending in .local.")
        raise SettingsError(text) from None
    parts = urlsplit(good)
    return f"{parts.scheme}://{parts.netloc}"


def update(patch: dict) -> dict:
    """Change url, app_url, publish or token. Raises SettingsError."""
    with _lock:
        data = get_settings()
        new_token = patch.get("token")
        if new_token is not None:
            new_token = new_token.strip()
            if new_token and (not new_token.isascii()
                              or any(c.isspace() for c in new_token)):
                raise SettingsError("That token can't be used. Copy it again, all on one line.")
        if "url" in patch:
            url = _origin(patch["url"], "The Home Assistant address")
            # The token only ever goes to the machine it was typed in for.
            if urlsplit(url).hostname != urlsplit(data["url"]).hostname \
                    and new_token is None:
                new_token = "" if data["url"] else None
            data["url"] = url
        if "app_url" in patch:
            data["app_url"] = _origin(patch["app_url"], "This app's address")
        if "publish" in patch:
            data["publish"] = bool(patch["publish"])
        if new_token == "":
            try:
                os.remove(_path("token"))
            except FileNotFoundError:
                pass
        elif new_token:
            _write("token", new_token)
        _write("settings.json", json.dumps(data, indent=2))
    return data


def services_for(user_id: str) -> list[str]:
    return get_settings()["people"].get(str(user_id), [])


def set_services(user_id: str, services: list[str]) -> list[str]:
    with _lock:
        data = get_settings()
        data["people"][str(user_id)] = services
        _write("settings.json", json.dumps(data, indent=2))
    return services


def forget(user_id: str) -> None:
    """The person's account has been removed."""
    with _lock:
        data = get_settings()
        if data["people"].pop(str(user_id), None) is not None:
            _write("settings.json", json.dumps(data, indent=2))


def link_key() -> bytes:
    with _lock:
        key = _text("link.key")
        if len(key) < 32:
            key = secrets.token_hex(32)
            _write("link.key", key)
    return key.encode()
