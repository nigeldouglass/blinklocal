"""Sending one alert through Home Assistant's notify services.

https://companion.home-assistant.io/docs/notifications/notifications-basic/
"""

import asyncio
import logging

from . import client, pictures, store
from .client import HomeAssistantError

log = logging.getLogger("homeassistant.alerts")

URGENT = {"high", "urgent", "max", "time-sensitive"}


def available() -> bool:
    """Set up, so people can pick it. Doesn't ask whether it is running."""
    return store.configured()


def has_device(user: dict) -> bool:
    """Whether this person has picked somewhere for their alerts to go."""
    return bool(store.services_for(user.get("id") or ""))


def replaces(user: dict) -> bool:
    """The phone app puts a message with the same tag in place of the one
    before. A speaker or an email would only say it twice."""
    return any(s.startswith("mobile_app_")
               for s in store.services_for(user.get("id") or ""))


def _is_urgent(priority) -> bool:
    if isinstance(priority, (int, float)):     # ntfy's 1 to 5
        return priority >= 4
    return str(priority or "").lower() in URGENT


def _message(alert: dict, service: str) -> dict:
    title = str(alert.get("title") or "Blink")
    message = str(alert.get("message") or alert.get("summary") or title)
    out = {"title": title, "message": message}
    if not service.startswith("mobile_app_"):
        return out                  # a speaker or email has no use for the rest
    data = {}
    picture = pictures.link(alert.get("picture_path"))
    if picture:
        data["image"] = picture
    url = str(alert.get("url") or "")
    if url and not url.startswith(("http://", "https://")):
        base = store.get_settings()["app_url"]
        url = f"{base}/{url.lstrip('/')}" if base else ""
    if url:
        data["url"] = data["clickAction"] = url      # iPhone, Android
    if alert.get("camera"):
        data["group"] = f"blink-{alert['camera']}"
    if alert.get("thread") or alert.get("clip_id"):
        # A later alert with the same tag takes the first one's place.
        data["tag"] = f"blink-{alert.get('thread') or alert['clip_id']}"
    if alert.get("update"):         # quietly: Android, iPhone
        data["alert_once"] = True
        data["push"] = {"interruption-level": "passive"}
    if _is_urgent(alert.get("priority")):
        data["push"] = {"interruption-level": "time-sensitive"}
        data.update(ttl=0, priority="high")
    if data:
        out["data"] = data
    return out


async def send_alert(alert: dict, user: dict) -> None:
    """Send to every device this person picked. Raises HomeAssistantError
    when none of them took it; a retry can then not send it twice."""
    services = store.services_for(user.get("id") or "")
    if alert.get("update"):
        services = [s for s in services if s.startswith("mobile_app_")]
    if not store.configured():
        raise HomeAssistantError("Home Assistant is not set up.")
    if not services:
        raise HomeAssistantError("No device has been picked for Home Assistant alerts.")

    def one(service):
        try:
            client.call("POST", f"/api/services/notify/{service}",
                        _message(alert, service))
            return None
        except HomeAssistantError as exc:
            log.warning("alert not sent to %s: %s", service, exc)
            return exc

    failed = await asyncio.gather(*(asyncio.to_thread(one, s) for s in services))
    if all(failed):
        raise failed[0]
