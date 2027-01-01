"""The morning summary: last night in one alert, at a time each person
chooses. "3 hedgehog visits and a fox at 2:10 AM".

It counts visits as the diary does, from 6 PM until the chosen time, and
opens that night's video, if there is one. It is made from what the AI saw, so it is only
sent while the AI is connected. If the AI or the server is away at the
chosen time, it goes as soon as both are back, until noon.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta

from ..diary import counting
from . import channels, people, settings_store, state

log = logging.getLogger("notifications.morning")

EVENING = 18                            # the hour a night starts here
EARLIEST, LATEST = "04:00", "11:00"     # what can be chosen
TOO_LATE = 12
LOOK_SECONDS = 30
MAX_NAMED = 4
# How long to wait for the night's video, when one is made each morning.
VIDEO_MINUTES = 15

_task: asyncio.Task | None = None
_clips = None


# ---------------------------------------------------------------- running

def start(clip_store=None) -> None:
    global _task, _clips
    _clips = clip_store
    if _task is None or _task.done():
        _task = asyncio.create_task(_run(), name="alert-morning")


async def stop() -> None:
    global _task
    task, _task = _task, None
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _run() -> None:
    while True:
        await asyncio.sleep(LOOK_SECONDS)
        try:
            await asyncio.to_thread(look)
        except Exception:  # noqa: BLE001 - one bad look must not end it
            log.exception("could not make the morning summary")


def _due(local: datetime, told: dict) -> list[tuple[dict, dict]]:
    from ..account import store as accounts
    if local.hour >= TOO_LATE:
        return []
    out = []
    for account in accounts.list_users():
        if account.get("disabled"):
            continue
        user = accounts.public_user(account)
        mine = people.get_settings(user["id"])
        if (mine["enabled"] and mine["morning"]["enabled"]
                and local.strftime("%H:%M") >= mine["morning"]["time"]
                and told.get(user["id"]) != local.date().isoformat()
                and not settings_store.in_quiet_hours(mine["quiet_hours"], local)
                and channels.for_person(user, mine)):
            out.append((user, mine))
    return out


def look(now: float | None = None) -> int:
    """Raise an event for everyone whose summary is due. Returns how many."""
    from ..ai import connected
    from . import delivery
    local = datetime.fromtimestamp(time.time() if now is None else now)
    with state._lock:
        told = state.load()["morning_told"]
    due = _due(local, told)
    if not due or not connected.connected():
        return 0
    page = _video_page(local)
    if page is None:
        due = [(u, m) for u, m in due if _minutes_after(local, m) >= VIDEO_MINUTES]
        if not due:
            return 0
    clips = _library()
    today = local.date()
    made = [(user, summary(clips, local, mine)) for user, mine in due]
    with state._lock:
        st = state.load()
        for user, (title, body, clip_id) in made:
            event = state.add_event(st, "", "morning", title, body)
            event.update({"for": user["id"], "clip_id": clip_id,
                          "page": page or "#/highlights"})
            st["morning_told"][user["id"]] = today.isoformat()
        state.save(st)      # what was told and the event in one write
    delivery.wake()
    return len(made)


def _minutes_after(local: datetime, mine: dict) -> int:
    hour, minute = map(int, mine["morning"]["time"].split(":"))
    return local.hour * 60 + local.minute - hour * 60 - minute


def _video_page(local: datetime) -> str | None:
    """Where last night's video is. None while it may still be being made."""
    from ..highlights import picking, shelf
    try:
        videos = shelf.Shelf()
        name = shelf.make_id(picking.NIGHT, local.date() - timedelta(days=1))
        if videos.get(name):
            return f"#/highlights/{name}"
        settings = videos.settings()
        coming = settings["auto"] and local.strftime("%H:%M") >= settings["time"]
        return None if coming else "#/highlights"
    except Exception:  # noqa: BLE001 - the summary matters more than the link
        log.exception("could not look for last night's video")
        return "#/highlights"


def _library() -> list[dict]:
    from ..clips import services
    return services.list_clips(_clips, limit=0)["clips"] if _clips is not None else []


# ---------------------------------------------------------------- wording

def _clock(at: datetime) -> str:
    return at.strftime("%I:%M %p").lstrip("0").upper()


def _a(word: str) -> str:
    return ("an " if word[0] in "aeiou" else "a ") + word


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _checked(clip: dict) -> bool:
    from ..ai import service
    return bool(clip.get("tags")) or service.is_tagged(clip["id"])


def summary(clips, local: datetime, mine: dict) -> tuple[str, str, str | None]:
    """(title, text, the clip for the picture) for the night before local."""
    start = datetime.combine(local.date() - timedelta(days=1),
                             datetime.min.time()).replace(hour=EVENING)
    hour, minute = map(int, mine["morning"]["time"].split(":"))
    end = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    muted = {str(c).strip().lower() for c in mine["muted_cameras"]}
    night = [c for c in clips
             if (at := counting.local_time(c.get("timestamp"))) and start <= at < end
             and str(c.get("camera") or "").strip().lower() not in muted]
    visits: dict[str, list] = {}
    for visit in counting.find_visits(night):
        visits.setdefault(visit["animal"], []).append(visit)
    unsure = visits.pop(counting.UNSURE, [])
    named = sorted(visits.items(), key=lambda v: (-len(v[1]), v[0]))

    parts = [f"{len(vs)} {animal} visits" if len(vs) > 1
             else f"{_a(animal)} at {_clock(vs[0]['start'])}"
             for animal, vs in named[:MAX_NAMED]]
    more = sum(len(vs) for _animal, vs in named[MAX_NAMED:])
    if more:
        parts.append(f"{more} other visit{'s' if more > 1 else ''}")
    lines = []
    if parts:
        said = _join(parts)
        lines.append(said[0].upper() + said[1:] + ".")
    elif night and not unsure:
        lines.append("No animals were seen.")
    if unsure:
        n = len(unsure)
        lines.append(f"{n} {'more ' if parts else ''}visit{'s' if n > 1 else ''} by "
                     "an animal the AI couldn't name.")
    count = len(night)
    lines.append(f"{count} clip{'s' if count != 1 else ''} in all." if count
                 else "Nothing was recorded.")
    missed = sum(1 for c in night if not _checked(c))
    if missed:
        lines.append(f"The AI hasn't checked {missed} of them." if missed < count
                     else "The AI hasn't checked any of them yet.")
        if missed == count:     # then nobody knows whether animals were seen
            lines = [ln for ln in lines if ln != "No animals were seen."]
    # The least common animal makes the most interesting picture.
    shown = named[-1][1][0] if named else unsure[0] if unsure else None
    picture = shown["clips"][0]["id"] if shown else None
    return "Last night", " ".join(lines), picture
