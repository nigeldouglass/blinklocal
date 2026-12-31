"""The blinkpy side of arming. Everything async here runs on the Blink loop.

blinkpy sends the command and waits for Blink to say it is done, but it
throws the outcome away and does not change its own copy of the state.
So each change is read back with one light request, and only what Blink
then says is believed.
"""

import asyncio
import logging
from collections.abc import Mapping

log = logging.getLogger("arming.blink")

# "System is busy" is common while a clip is being saved.
BUSY_WAITS = (0, 5, 10)
# Blink can take a moment to show a change it has accepted.
READ_WAITS = (0, 6)


class ArmError(Exception):
    """The change did not happen. The message is shown to people."""


class Unconfirmed(ArmError):
    """Blink took the command, but its state could not be read back."""


# ------------------------------------------------------------- reading

def systems(blink) -> dict:
    """network id -> sync module. Cameras without a sync module of their
    own share a network's switch, so there is one entry per network."""
    found = getattr(blink, "sync", None)
    found = found.values() if isinstance(found, Mapping) else found or []
    out = {}
    for sync in found:
        out.setdefault(str(getattr(sync, "network_id", "")), sync)
    return out


def cameras(blink) -> dict:
    """camera id -> camera."""
    return {str(c.camera_id): c for c in blink.cameras.values()}


def system_armed(sync) -> bool | None:
    """True, False, or None when Blink has not said. Reads the answer
    itself, because blinkpy's sync.arm marks the module unavailable when
    there isn't one."""
    try:
        value = sync.network_info["network"]["armed"]
    except (AttributeError, KeyError, TypeError):
        return None
    return value if isinstance(value, bool) else None


def camera_on(cam) -> bool | None:
    """Whether the camera's own motion detection is on. A Mini's .arm is
    the system's state, so ask for motion_enabled first."""
    for attr in ("motion_enabled", "arm"):
        value = getattr(cam, attr, None)
        if isinstance(value, bool):
            return value
    return None


# ------------------------------------------------------------- changing

def _busy(answer) -> bool:
    return isinstance(answer, dict) and "busy" in str(answer.get("message", "")).lower()


async def _send(call) -> None:
    answer = None
    for wait in BUSY_WAITS:
        await asyncio.sleep(wait)
        answer = await call()
        if not _busy(answer):
            break
    if _busy(answer):
        raise ArmError("Blink says the system is busy. Try again in a minute.")
    if answer is None:
        raise ArmError("Blink did not answer.")
    if isinstance(answer, dict) and answer.get("message") and "id" not in answer:
        raise ArmError(f"Blink refused: {answer['message']}")


async def _confirm(want: bool, read) -> None:
    """read() asks Blink and returns True, False or None."""
    now = None
    for wait in READ_WAITS:
        await asyncio.sleep(wait)
        try:
            now = await read()
        except Exception as exc:  # noqa: BLE001 - same as no answer
            log.warning("could not read the state back: %s: %s",
                        type(exc).__name__, exc)
            now = None
        if now is want:
            return
    if now is None:
        raise Unconfirmed("Blink took the change but has not confirmed it. "
                          "This page shows the last state Blink gave.")
    raise ArmError("Blink still reports the old state.")


async def set_system(blink, sync, want: bool) -> None:
    await _send(lambda: sync.async_arm(want))
    # A camera with no sync module reads its state from the home screen.
    from_home = isinstance(getattr(type(sync), "network_info", None), property)

    async def read():
        if from_home:
            await blink.get_homescreen()
            return system_armed(sync)
        before = sync.network_info
        await sync.get_network_info()
        now = system_armed(sync)
        if now is None:
            sync.network_info = before
        return now

    await _confirm(want, read)


async def set_camera(blink, cam, want: bool) -> None:
    await _send(lambda: cam.async_arm(want))
    sync = cam.sync

    async def read():
        # Minis and doorbells are described on the home screen.
        info = sync.get_unique_info(cam.name)
        if info is not None:
            await blink.get_homescreen()
            info = sync.get_unique_info(cam.name)
        info = await sync.get_camera_info(cam.camera_id, unique_info=info)
        now = (info or {}).get("enabled")
        if not isinstance(now, bool):
            return None
        # Where blinkpy itself keeps it, so alerts and the next page
        # load see the change before the next full refresh.
        cam.motion_enabled = now
        return now

    await _confirm(want, read)
