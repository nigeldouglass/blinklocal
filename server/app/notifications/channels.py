"""The ways an alert can reach a person.

A channel registers itself once:

    channels.register("ntfy", "ntfy app", send, available)

    async def send(alert: dict, user: dict) -> None    raises on failure
    def available() -> bool                            quick, no network

alert has every one of ALERT_KEYS, None where not known:

    kind          motion, armed, low_battery, absence, morning, system
                  (admins) or test
    title         "Hedgehog at Upper nest box"
    message       the sentence and the time, ready to show
    camera, camera_id, clip_id
    clip_time     UTC ISO string
    tags          the clip's tags (a list) once the AI has looked
    summary       the AI's sentence on its own
    picture_path  a .jpg on this server
    url           opens the clip in this app
    priority      1 (lowest) to 5, 3 is normal
    thread        names the notification, so that a later alert with the
                  same thread can take its place
    update        true for that later alert: it should not make a sound

user is the account without its password record (id, email, name, role).
"""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

ALERT_KEYS = ("kind", "title", "message", "camera", "camera_id", "clip_id",
              "clip_time", "tags", "summary", "picture_path", "url",
              "priority", "thread", "update")


@dataclass(frozen=True)
class Channel:
    name: str
    label: str
    send: Callable[[dict, dict], Awaitable[None]]
    available: Callable[[], bool]
    # Whether it is set up for one person, when that takes a step of
    # their own. None means there is nothing for them to do.
    ready: Callable[[dict], bool] | None = None
    # Used by people who have not switched it on or off.
    default_on: bool = False
    # Whether an alert with "update" replaces the one before it on this
    # person's phone. None means never, so they are not sent one.
    replaces: Callable[[dict], bool] | None = None


_channels: dict[str, Channel] = {}


def register(name, label, send, available, ready=None, default_on=False,
             replaces=None) -> None:
    _channels[name] = Channel(name, label, send, available, ready, default_on,
                              replaces)


def get(name: str) -> Channel | None:
    return _channels.get(name)


def usable() -> list[Channel]:
    """Channels this server can send through now."""
    out = []
    for channel in _channels.values():
        try:
            if channel.available():
                out.append(channel)
        except Exception:  # noqa: BLE001 - a broken channel is not available
            pass
    return out


def is_on(channel: Channel, settings: dict[str, Any]) -> bool:
    return bool(settings["channels"].get(channel.name, channel.default_on))


def is_ready(channel: Channel, user: dict) -> bool:
    return channel.ready is None or bool(channel.ready(user))


def for_person(user: dict, settings: dict[str, Any]) -> list[Channel]:
    return [c for c in usable() if is_on(c, settings) and is_ready(c, user)]


def alert(**known) -> dict[str, Any]:
    """An alert with every key present."""
    unknown = set(known) - set(ALERT_KEYS)
    if unknown:
        raise TypeError(f"Unknown alert keys: {', '.join(sorted(unknown))}")
    return {**dict.fromkeys(ALERT_KEYS), "priority": 3, **known}
