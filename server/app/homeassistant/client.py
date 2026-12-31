"""Home Assistant's REST API, with errors in plain words.

Blocking, so call it from a thread. urllib is enough, as for ntfy.
https://contributors.home-assistant.io/core/internals/rest-api/
"""

import json
import socket
import ssl
import urllib.error
import urllib.request

from . import store

TIMEOUT_SECONDS = 10
ANSWER_MAX = 20 * 1024 * 1024


class HomeAssistantError(Exception):
    """The message is shown to people. status is the HTTP status, if any."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to another address."""

    def redirect_request(self, *args, **kwargs):
        return None


# No proxies either: this is a direct call on the home network.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _reason(exc: Exception) -> str:
    cause = getattr(exc, "reason", exc)
    if isinstance(cause, ssl.SSLCertVerificationError):
        return ("This server does not trust Home Assistant's certificate. "
                "Try the address that starts with http://.")
    if isinstance(cause, ssl.SSLError):
        return ("Home Assistant did not answer over https. "
                "Try the address that starts with http://.")
    if isinstance(cause, socket.gaierror):
        return ("That name could not be found on the network. "
                "Try Home Assistant's IP address instead.")
    if isinstance(cause, (TimeoutError, socket.timeout)):
        return "Home Assistant did not answer in time."
    if isinstance(cause, ConnectionRefusedError):
        return "Nothing answered at that address. Check the port, usually 8123."
    return "Home Assistant can't be reached. Check the address, and that it is running."


def call(method: str, path: str, body=None):
    url, token = store.get_settings()["url"], store.token()
    if not url or not token:
        raise HomeAssistantError("Home Assistant is not set up.")
    request = urllib.request.Request(
        url + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"})
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as answer:
            text = answer.read(ANSWER_MAX)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise HomeAssistantError(_refused(exc.code, path), exc.code) from None
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise HomeAssistantError(_reason(exc)) from None
    except Exception:  # noqa: BLE001 - http.client's own errors
        raise HomeAssistantError("That address answered, but not as Home Assistant does.") from None
    if method == "DELETE":
        return None
    try:
        return json.loads(text)
    except ValueError:
        raise HomeAssistantError("That address answered, but not as Home Assistant does.") from None


def _refused(code: int, path: str) -> str:
    if code in (401, 403):
        if path.startswith(("/api/states", "/api/events")):
            return ("Home Assistant refused. The token must come from an "
                    "administrator's profile.")
        return ("Home Assistant refused the token. Make a new one in your "
                "Home Assistant profile, under Security.")
    if 300 <= code < 400:
        return "That address sends visitors somewhere else. Use Home Assistant's own address."
    if code == 503:
        return "Home Assistant is starting or shutting down. Try again in a minute."
    if path.startswith("/api/services/") and code in (400, 404, 500):
        return "Home Assistant could not send to that device. It may have been removed."
    if code == 404:
        return "That address answered, but not as Home Assistant does."
    return f"Home Assistant answered with error {code}."


def check() -> dict:
    """For the Test button. Raises HomeAssistantError."""
    hello = call("GET", "/api/")
    if not isinstance(hello, dict) or "message" not in hello:
        raise HomeAssistantError("That address answered, but not as Home Assistant does.")
    about = call("GET", "/api/config")
    about = about if isinstance(about, dict) else {}
    return {"ok": True, "version": about.get("version"),
            "name": about.get("location_name")}


def notify_services() -> list[dict]:
    """[{id: "mobile_app_x", name: "X", phone: bool}]: the places Home
    Assistant can send a message to. The two left out are not places:
    "send_message" needs an entity and "notify" picks one by itself."""
    found = []
    for domain in call("GET", "/api/services") or []:
        if isinstance(domain, dict) and domain.get("domain") == "notify":
            for service in domain.get("services") or {}:
                if service in ("send_message", "notify"):
                    continue
                phone = service.startswith("mobile_app_")
                name = service[len("mobile_app_"):] if phone else service
                name = name.replace("_", " ").strip()
                found.append({"id": service, "phone": phone,
                              "name": name[:1].upper() + name[1:]})
    return sorted(found, key=lambda s: (not s["phone"], s["name"]))
