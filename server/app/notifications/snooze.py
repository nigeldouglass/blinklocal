"""Pausing one camera's movement alerts for one person.

Kept with that person's other choices (people.py), as the times it
started and ends, so it survives a restart and ends by itself. Only
movement is paused: a low battery is told once, so holding it back would
lose it, and problems with the system are never held back.
"""

import time
from datetime import datetime, timedelta

from . import people

HOURS = {"30m": 0.5, "1h": 1, "3h": 3}
LABELS = {"30m": "30 minutes", "1h": "1 hour", "3h": "3 hours",
          "morning": "Until tomorrow morning"}
MORNING = 7
# Before this, "tomorrow morning" means the one about to come.
NIGHT_ENDS = 5
# An ended snooze is kept this long, because the AI may still be looking
# at a clip that was recorded during it.
KEEP_SECONDS = 2 * 3600


def _key(camera) -> str:
    return str(camera or "").strip().lower()


def end_of(choice: str, now: float) -> float:
    if choice in HOURS:
        return now + HOURS[choice] * 3600
    if choice != "morning":
        raise ValueError("Choose 30m, 1h, 3h or morning.")
    local = datetime.fromtimestamp(now)
    day = local.date() + timedelta(days=0 if local.hour < NIGHT_ENDS else 1)
    return datetime(day.year, day.month, day.day, MORNING).timestamp()


def stored(user_id: str) -> dict[str, dict]:
    found = people.get_extra(user_id, "snoozes")
    if not isinstance(found, dict):
        return {}
    return {k: s for k, s in found.items() if isinstance(s, dict) and all(
        isinstance(s.get(t), (int, float)) for t in ("from", "until"))}


def _save(user_id: str, snoozes: dict, now: float) -> None:
    kept = {k: s for k, s in snoozes.items() if s["until"] > now - KEEP_SECONDS}
    people.set_extra(user_id, "snoozes", kept or None)


def start(user_id: str, camera: str, choice: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    name = camera.strip() if isinstance(camera, str) else ""
    if not 0 < len(name) <= 100:
        raise ValueError("Say which camera.")
    until = end_of(choice, now)
    with people._lock:
        mine = stored(user_id)
        old = mine.get(_key(name))
        began = old["from"] if old and old["until"] > now else now
        if _key(name) not in mine and len(mine) >= people.MAX_CAMERAS:
            raise ValueError("Too many cameras are paused.")
        mine[_key(name)] = {"camera": name, "from": began, "until": until}
        _save(user_id, mine, now)


def end(user_id: str, camera: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    with people._lock:
        mine = stored(user_id)
        found = mine.get(_key(camera))
        if found and found["until"] > now:
            found["until"] = now
            _save(user_id, mine, now)


def active(user_id: str, now: float | None = None) -> list[dict]:
    """[{camera, until}] for the settings pages, until in unix time."""
    now = time.time() if now is None else now
    return [{"camera": s.get("camera") or k, "until": s["until"]}
            for k, s in stored(user_id).items() if s["from"] <= now < s["until"]]


def covers(snoozes: dict, camera, *moments) -> bool:
    """Whether any of these unix times falls in the camera's snooze."""
    found = snoozes.get(_key(camera))
    return bool(found) and any(
        m is not None and found["from"] <= m < found["until"] for m in moments)


def options(now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    return [{"id": c, "label": LABELS[c], "until": end_of(c, now)} for c in LABELS]
