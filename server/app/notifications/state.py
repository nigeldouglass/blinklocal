"""Cached state for the notifications poller: data/notifications_state.json.

Holds what the poller has already seen (to dedupe), the last armed state
per camera, the battery level at the last low-battery alert, and the
recent event list that GET /api/notifications/events serves to the Home
alert strip. Self-contained: no other module writes this file.
"""

import json
import logging
import os
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger("notifications.state")

DATA_DIR = os.environ.get("DATA_DIR", "/data")
STATE_FILE = os.path.join(DATA_DIR, "notifications_state.json")

SYSTEM = "system"  # the type of events about this server, for admins
MAX_EVENTS = 200  # recent events kept for the Home alert strip

_lock = threading.Lock()


def _empty() -> dict[str, Any]:
    return {
        "seen": {},          # dedupe key -> unix timestamp last recorded
        "motion_seen": {},   # camera name -> start times of clips alerted
        "last_armed": {},    # camera name -> armed (bool)
        "battery_alerted": {},  # camera name -> battery % at the last alert
        # user id -> camera -> the last alert sent: {"time", "rank"}
        "last_sent": {},
        # user id -> channel -> {"time", "detail"}, until one gets through
        "failures": {},
        # user id -> the latest alert other cameras can join (nearby.py)
        "groups": {},
        # user id -> animal -> the night it was last seen, once the person
        # has been told it is missing (unusual.py)
        "absence_told": {},
        # user id -> the date of their last morning summary (morning.py)
        "morning_told": {},
        "events": [],        # newest first
    }


def load() -> dict[str, Any]:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        state = _empty()
        state.update({k: v for k, v in data.items()
                      if k in state and isinstance(v, type(state[k]))})
        return state
    except FileNotFoundError:
        return _empty()
    except (ValueError, AttributeError, OSError):
        log.error("notifications state file unreadable; starting fresh")
        return _empty()


def save(state: dict[str, Any]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=".notif-state-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
        os.replace(tmp, STATE_FILE)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add_event(
    state: dict[str, Any],
    camera: str,
    event_type: str,
    title: str,
    body: str = "",
    category: str | None = None,
) -> dict[str, Any]:
    """Append an event to the state (kept newest first) and return it."""
    event = {
        "id": uuid.uuid4().hex[:12],
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "camera": camera,
        "type": event_type,
        "category": category,
        "title": title,
        "body": body,
        # Filled in by delivery.py: user id -> what happened for them.
        "people": {},
        "waiting": True,
        "noted_at": time.time(),
    }
    state["events"] = ([event] + state.get("events", []))[:MAX_EVENTS]
    return event


def already_seen(state: dict[str, Any], key: str, within_seconds: float) -> bool:
    """True when key was recorded within the last within_seconds."""
    last = state.get("seen", {}).get(key, 0)
    return (time.time() - last) < within_seconds


def mark_seen(state: dict[str, Any], key: str) -> None:
    state.setdefault("seen", {})[key] = time.time()


def recent_events(limit: int = 20, user_id: str | None = None,
                  admin: bool = False) -> list[dict[str, Any]]:
    """Recent events, newest first. Each says only what happened for
    user_id: nobody sees what another person chose to be told about.
    Those about this server are left out for anyone but an admin, and
    those meant for one person ("for") for anyone but them."""
    with _lock:
        events = [e for e in load()["events"]
                  if (admin or e.get("type") != SYSTEM)
                  and ("for" not in e or e["for"] == user_id)][:limit]
    out = []
    for event in events:
        event = dict(event)
        everyone = event.pop("people", None) or {}
        event.pop("waiting", None)
        event.pop("noted_at", None)
        event.pop("for", None)
        if everyone or "notified" not in event:  # else: from an older version
            mine = (everyone.get(user_id) or {}).get("status")
            event["notified"] = mine == "sent"
            event["suppress_reason"] = None if mine in (None, "sent") else mine
        out.append(event)
    return out


def failures(user_id: str) -> dict[str, dict[str, str]]:
    """Channels whose last alert to this person did not go through."""
    with _lock:
        mine = load()["failures"].get(user_id)
    return mine if isinstance(mine, dict) else {}


def forget(user_id: str) -> None:
    """The person's account has been removed."""
    with _lock:
        state = load()
        found = [box.pop(user_id) for box in
                 [state[k] for k in ("last_sent", "failures", "groups",
                                  "absence_told", "morning_told")]
                 + [e["people"] for e in state["events"]
                    if isinstance(e, dict) and isinstance(e.get("people"), dict)]
                 if user_id in box]
        if found:
            save(state)
