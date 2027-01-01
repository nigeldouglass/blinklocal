"""Watch for new camera events.

About once a minute the poller asks the sync module for new clips (see
clips/index.py; a full refresh of everything runs every 5 minutes) and
records an event when something new happens:

- motion: blinkpy reports a new clip. Each clip alerts once: its start
  time is remembered per camera, however often blinkpy repeats it.
- armed: the system, or one camera's own motion detection, was turned
  on or off since the last poll.
- low_battery: camera battery fell to the configured threshold.
  Re-alerts only after a further 10 point drop, and clears when the
  battery recovers above threshold + 5. Most Blink cameras report a
  word ("ok" or "low"): "low" alerts once, and "ok" clears it.

Every event is recorded in the state file. Who is told about it, when and
in what words is decided in delivery.py.
"""

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

from ..arming import blink as arming
from ..clips import index as clips_index
from . import delivery, morning, people, settings_store, state, unusual

log = logging.getLogger("notifications.poller")

POLL_INTERVAL = float(os.environ.get("NOTIFICATIONS_POLL_INTERVAL", "30"))
# How often to ask for new clips. Doubles, up to the slowest, while the
# sync module is not answering ("System is busy").
CHECK_SECONDS = float(os.environ.get("NOTIFICATIONS_CHECK_SECONDS", "60"))
CHECK_SECONDS_SLOWEST = 300
# Only for motion blinkpy reports without a clip time.
MOTION_DEDUPE_SECONDS = float(os.environ.get("NOTIFICATIONS_MOTION_DEDUPE_SECONDS", "600"))
MOTION_TIMES_KEPT = 50
BATTERY_REALERT_DROP = 10
BATTERY_RECOVER_MARGIN = 5

_task: asyncio.Task | None = None
_check = {"next": 0.0, "wait": CHECK_SECONDS}


# ---------------------------------------------------------------- public

async def start_poller(session, clip_store=None, busy=None) -> None:
    """Start the background polling task. Safe to call more than once.

    busy() returning True skips the check for new clips, so it cannot get
    in the way of a live view or a clip being copied."""
    global _task
    delivery.start(clip_store)
    unusual.start(session, clip_store)
    morning.start(clip_store)
    if _task is not None and not _task.done():
        return
    _task = asyncio.create_task(_loop(session, clip_store, busy), name="notifications-poller")
    log.info("notification poller started (every %ss)", int(POLL_INTERVAL))


async def stop_poller() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
    await morning.stop()
    await unusual.stop()
    await delivery.stop()


async def record_event(camera: str, event_type: str, title: str,
                       body: str = "", category: str | None = None) -> dict:
    """Record an event and tell the people who want to know. For other
    parts of the app: a type of their own goes to admins only."""
    with state._lock:  # short: file I/O only, no awaits inside
        st = state.load()
        event = state.add_event(st, camera, event_type, title, body, category)
        state.save(st)
    delivery.wake()
    return event


def health_event(event: dict) -> None:
    """A problem the health watch found, or its end. Goes to admins only.
    Called on the health thread (health.register_listener)."""
    with state._lock:
        st = state.load()
        state.add_event(st, "", state.SYSTEM, event["title"], event["message"])
        state.save(st)
    delivery.wake()


# ---------------------------------------------------------------- loop

async def _loop(session, clip_store=None, busy=None) -> None:
    while True:
        try:
            await asyncio.sleep(POLL_INTERVAL)
            await _tick(session, clip_store, busy)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad poll must not kill the loop
            log.exception("notification poll failed")


async def _tick(session, clip_store=None, busy=None) -> None:
    if not people.anyone_wants_alerts():
        clips_index.take_detections()  # not news by the time someone does
        return
    settings = settings_store.get_settings()
    if getattr(session, "state", None) != "logged_in" or getattr(session, "blink", None) is None:
        return

    cameras = list(session.blink.cameras.values())
    if not cameras:
        return

    # Ask first (awaits, no lock held), then record what was found under
    # the lock in one synchronous pass.
    await _check_for_clips(session.blink, clip_store, busy)
    detections = clips_index.take_detections()

    with state._lock:
        st = state.load()
        found = _collect_events(st, cameras, settings, detections)
        # Saved even with nothing new, to keep what was seen this time.
        state.save(st)
    if found:
        delivery.wake()


def _collect_events(st: dict, cameras: list, settings: dict,
                    detections: list = ()) -> list[dict]:
    """Synchronous: append new events to the state. detections come from
    clips_index.take_detections()."""
    threshold = settings.get("battery_threshold_pct", 20)
    pending: list[dict] = []

    for found in detections:
        pending.extend(_motion_events(st, found))

    # The whole system. Its key can't be a camera's name in last_armed.
    systems = {str(getattr(s, "network_id", "")): s
               for s in (getattr(c, "sync", None) for c in cameras) if s is not None}
    for network, sync in systems.items():
        armed, key = arming.system_armed(sync), f"system:{network}"
        known = st.setdefault("last_armed", {})
        if armed is not None and known.get(key) != armed:
            first = key not in known
            known[key] = armed
            if not first:
                pending.append(state.add_event(
                    st, str(getattr(sync, "name", "") or "Blink").strip(), "armed",
                    f"Blink system {'armed' if armed else 'disarmed'}",
                    "Cameras record movement." if armed
                    else "No camera records movement until it is armed again.",
                ))

    for cam in cameras:
        name = getattr(cam, "name", "camera")

        # armed / disarmed
        armed = _armed_state(cam)
        if armed is not None and st.get("last_armed", {}).get(name) != armed:
            first = name not in st.get("last_armed", {})
            st.setdefault("last_armed", {})[name] = armed
            if not first:  # the first poll only remembers the state
                pending.append(state.add_event(
                    st, name, "armed",
                    f"{name} {'armed' if armed else 'disarmed'}",
                    f"{name} is now {'armed' if armed else 'disarmed'}.",
                ))

        # low battery
        battery = _battery_level(cam)
        word = _battery_word(cam)
        if word is not None:
            alerted = st.setdefault("battery_alerted", {})
            if word != "low":
                alerted.pop(name, None)
            elif name not in alerted:
                alerted[name] = 0
                pending.append(state.add_event(
                    st, name, "low_battery",
                    f"Low battery: {name}",
                    f"Blink says the {name} battery is low.",
                ))
        elif battery is not None:
            alerted_at = st.get("battery_alerted", {}).get(name)
            if battery <= threshold and (
                alerted_at is None or battery <= alerted_at - BATTERY_REALERT_DROP
            ):
                st.setdefault("battery_alerted", {})[name] = battery
                pending.append(state.add_event(
                    st, name, "low_battery",
                    f"Low battery: {name} {battery}%",
                    f"{name} battery is at {battery}%.",
                ))
            elif battery > threshold + BATTERY_RECOVER_MARGIN and alerted_at is not None:
                st["battery_alerted"].pop(name, None)  # recovered; allow the next alert

    ids = {str(getattr(c, "name", "")).strip(): getattr(c, "camera_id", None)
           for c in cameras}
    for event in pending:
        event["camera"] = str(event["camera"]).strip()
        event["camera_id"] = ids.get(event["camera"])
    return pending


# ---------------------------------------------------------------- motion

async def _check_for_clips(blink, clip_store, busy) -> None:
    now = time.monotonic()
    if now < _check["next"] or (busy is not None and busy()):
        return
    try:
        answered = await clips_index.check_new_clips(blink, clip_store)
    except Exception as exc:  # noqa: BLE001 - try again later
        log.warning("check for new clips failed: %s: %s",
                    type(exc).__name__, exc)
        answered = False
    _check["wait"] = CHECK_SECONDS if answered else min(
        _check["wait"] * 2, CHECK_SECONDS_SLOWEST)
    _check["next"] = now + _check["wait"] - 1


def _motion_events(st: dict, found: dict) -> list[dict]:
    """An event for each clip in a detection that has not had one yet,
    oldest first."""
    name = found["camera"]
    clips = {}
    for clip in found.get("clips") or []:
        moment = delivery.when(clip.get("time"))
        if moment is not None:
            clips[moment.astimezone(timezone.utc).isoformat(timespec="seconds")] = clip
    if not clips:
        if state.already_seen(st, f"motion:{name}", MOTION_DEDUPE_SECONDS):
            return []
        state.mark_seen(st, f"motion:{name}")
        log.info("motion at %s: no clip given", name)
        return [state.add_event(st, name, "motion", f"Motion at {name}",
                                "Motion detected by the camera.")]
    seen = st.setdefault("motion_seen", {}).setdefault(name, [])
    new = sorted(t for t in clips if t not in seen)
    st["motion_seen"][name] = (seen + new)[-MOTION_TIMES_KEPT:]
    events = []
    for at in new:
        event = state.add_event(st, name, "motion", f"Motion at {name}",
                                f"Motion at {delivery.clock(delivery.when(at))}.")
        event["time"] = event["clip_time"] = at
        event["on_drive"] = bool(clips[at].get("on_drive"))
        log.info("motion at %s: %s %s", name, at,
                 "on the USB drive" if event["on_drive"] else "in Blink's cloud")
        events.append(event)
    return events


def clip_tagged(camera, clip_time, tags, summary="") -> dict | None:
    """The AI has tagged a new clip. Called from the tagging thread.

    Puts what it saw into the clip's event and has the alerts looked at
    now. Clips with no event (older clips, live recordings) are left
    alone. Returns the event."""
    at = delivery.when(clip_time)
    name = str(camera or "").strip()
    if at is None:
        return None
    with state._lock:
        st = state.load()
        event = next((e for e in st["events"]
                      if e.get("type") == "motion" and e.get("camera") == name
                      and _near(e.get("clip_time"), at)), None)
        if event is None:
            return None
        delivery.describe(event, tags, str(summary or "").strip())
        state.save(st)
    delivery.wake()
    return event


def _near(iso, at: datetime) -> bool:
    other = delivery.when(iso)
    return other is not None and abs((other - at).total_seconds()) <= 2


# ---------------------------------------------------------------- helpers

def _armed_state(cam) -> bool | None:
    """Armed state of a camera, or None when blinkpy does not report it."""
    # A Mini's arm is the whole system's state, so ask for the camera's own
    # switch first. The last two names cover older versions.
    for attr in ("motion_enabled", "arm", "armed", "arm_status"):
        value = getattr(cam, attr, None)
        if isinstance(value, bool):
            return value
    return None


def _battery_level(cam) -> int | None:
    value = getattr(cam, "battery", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _battery_word(cam) -> str | None:
    """The battery state as a word, or None when it is a percentage,
    missing, or a word we do not know."""
    value = getattr(cam, "battery", None)
    word = value.strip().lower() if isinstance(value, str) else None
    return word if word in ("ok", "low") else None
