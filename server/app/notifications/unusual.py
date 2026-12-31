""""No hedgehog clips for 3 nights": noticing that an animal has stopped
turning up.

Nights are the diary's, noon to noon, and only finished ones count. A
missing clip means nothing if nobody was looking, so while anyone wants
this, a note is kept of which cameras could have recorded and had their
clips tagged, hour by hour (data/alerts/watch.json). A night counts only
if every camera that animal had been seen on was working in every hour it
had been seen in, and all of that night's clips there have tags.

Nothing is said until the animal was seen on MIN_SEEN of the
HISTORY_NIGHTS before, and then once for each absence.
"""

import asyncio
import json
import logging
import os
import tempfile
import threading
import time
from datetime import date, datetime, timedelta

from ..diary import counting
from . import channels, people, settings_store, state

log = logging.getLogger("notifications.unusual")

ANIMALS = tuple(a for a in counting.ANIMALS if a not in counting.NOT_HERE)

SAMPLE_SECONDS = 300
PER_HOUR = 3600 // SAMPLE_SECONDS
# Out of each hour's samples. A restart for an update is fine.
ENOUGH = 2 / 3
LOOK_SECONDS = 30 * 60
KEEP_NIGHTS = 30

HISTORY_NIGHTS = 14
MIN_SEEN = 5

# A night ends at noon. Nothing is sent after CIVIL_UNTIL.
CIVIL_FROM, CIVIL_UNTIL = 12, 20

# The app hears from Blink every few minutes when all is well.
BLINK_QUIET = 15 * 60
DRIVE_QUIET = 30 * 60

_lock = threading.RLock()
_task: asyncio.Task | None = None
_clips = None


# ---------------------------------------------------------------- running

def start(session, clip_store=None) -> None:
    global _task, _clips
    _clips = clip_store
    if _task is None or _task.done():
        _task = asyncio.create_task(_run(session), name="alert-absence")


async def stop() -> None:
    global _task
    task, _task = _task, None
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _run(session) -> None:
    look_at = 0.0
    while True:
        await asyncio.sleep(60)
        try:
            if not await asyncio.to_thread(_wanted):
                continue
            await asyncio.to_thread(sample, session)
            if time.monotonic() >= look_at:
                look_at = time.monotonic() + LOOK_SECONDS
                await asyncio.to_thread(look)
        except Exception:  # noqa: BLE001 - one bad look must not end it
            log.exception("could not check for missing animals")


def _users() -> list[dict]:
    from ..account import store as accounts
    return [accounts.public_user(u) for u in accounts.list_users()
            if not u.get("disabled")]


def _rule(settings: dict) -> dict | None:
    rule = settings["unusual"]["absence"]
    return rule if settings["enabled"] and rule["enabled"] and rule["animals"] else None


def _wanted() -> bool:
    return any(_rule(people.get_settings(u["id"])) for u in _users())


# ---------------------------------------------------------------- the note

def _path() -> str:
    return os.path.join(settings_store.DATA_DIR, "alerts", "watch.json")


def _read() -> dict:
    """{"slot", "nights": {night: {camera: [samples per hour]}},
    "latest": {animal: night}}. Starting again after damage is safe: it
    only means a longer wait."""
    try:
        with open(_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        if (isinstance(data["nights"], dict) and isinstance(data["latest"], dict)
                and all(isinstance(n, dict) and all(
                    isinstance(h, list) and len(h) == 24 for h in n.values())
                    for n in data["nights"].values())):
            return data
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError):
        log.error("alerts/watch.json was unreadable; starting again")
    return {"slot": 0, "nights": {}, "latest": {}}


def _write(data: dict) -> None:
    folder = os.path.dirname(_path())
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".watch-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, _path())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _key(camera) -> str:
    return str(camera or "").strip().lower()


def working(session, now: float) -> set[str]:
    """Cameras whose movement would be recorded, copied here and tagged
    now, as far as blinkpy's last answers say. Not known counts as no."""
    from ..arming import blink as arming
    from ..clips import index as clips_index
    from ..health import facts
    from . import delivery

    known = facts.blink(session)
    heard, drive = known["last_heard"], clips_index.last_answer.get("drive")
    if (not known["signed_in"] or not heard or now - heard > BLINK_QUIET
            or not drive or now - drive > DRIVE_QUIET
            or not delivery._tags_clips()):
        return set()
    syncs = {s["id"] for s in known["syncs"] if s["online"]
             and s["drive"]["full"] is not True and s["drive"]["active"] is not False}
    cams = arming.cameras(session.blink)
    out = set()
    for cam in known["cameras"]:
        it = cams.get(cam["id"])
        if (it is not None and cam["online"] and cam["sync_id"] in syncs
                and arming.camera_on(it) and arming.system_armed(getattr(it, "sync", None))
                and delivery._copies_clips(cam["name"])):
            out.add(_key(cam["name"]))
    return out


def sample(session, now: float | None = None) -> None:
    now = time.time() if now is None else now
    slot = int(now // SAMPLE_SECONDS)
    with _lock:
        data = _read()
        if data.get("slot") == slot:
            return
        data["slot"] = slot
        local = datetime.fromtimestamp(now)
        tonight = counting.night_of(local)
        oldest = (tonight - timedelta(days=KEEP_NIGHTS)).isoformat()
        data["nights"] = {n: v for n, v in data["nights"].items() if n >= oldest}
        night = data["nights"].setdefault(tonight.isoformat(), {})
        for camera in working(session, now):
            night.setdefault(camera, [0] * 24)[local.hour] += 1
        _write(data)


def _hours_of(night: date) -> dict[int, int]:
    """Local hour -> how often it comes round that night. One is missing
    or doubled when the clocks change."""
    at = datetime.combine(night, datetime.min.time()).replace(hour=12).timestamp()
    end = datetime.combine(night + timedelta(days=1),
                           datetime.min.time()).replace(hour=12).timestamp()
    out: dict[int, int] = {}
    while at < end:
        hour = datetime.fromtimestamp(at).hour
        out[hour] = out.get(hour, 0) + 1
        at += 3600
    return out


def _watched(data: dict, night: date, cameras: set, hours: set) -> bool:
    noted = data["nights"].get(night.isoformat()) or {}
    there = _hours_of(night)
    return all(noted.get(c, [0] * 24)[h] >= PER_HOUR * there[h] * ENOUGH
               for c in cameras for h in hours if h in there)


# ---------------------------------------------------------------- deciding

def _library() -> list[dict]:
    from ..clips import services
    return services.list_clips(_clips, limit=0)["clips"] if _clips is not None else []


def _busy() -> bool:
    from ..ai import backfill
    return bool(backfill.status().get("running"))


def _blocked() -> set[str]:
    from ..ai import store
    return {str(t).strip().lower() for t in store.load_settings().get("blocked_tags") or []}


def _tagged(clip: dict) -> bool:
    from ..ai import service
    return bool(clip.get("tags")) or service.is_tagged(clip["id"])


def assess(animals, now: float | None = None) -> dict[str, dict]:
    """What the library says of each animal:

    nights   finished nights in a row that were watched and had no clip
             that is, or could be, this animal
    seen     nights it was seen on, of the HISTORY_NIGHTS before those
    last     its last certain clip: {camera, time, night}, or None
    latest   the last night with a clip that could be it
    stopped  what cut the run of nights short: "seen", "not_watched" or
             "untagged"
    ready    whether that is enough to go on
    """
    now = time.time() if now is None else now
    tonight = counting.night_of(datetime.fromtimestamp(now))
    found: dict[str, list] = {a: [] for a in animals}
    maybe: dict[str, date] = {}
    untagged: dict[date, set] = {}
    for clip in _library():
        at = counting.local_time(clip.get("timestamp"))
        if at is None or counting.night_of(at) > tonight:
            continue
        night, camera = counting.night_of(at), _key(clip.get("camera"))
        if (tonight - night).days <= KEEP_NIGHTS and not _tagged(clip):
            untagged.setdefault(night, set()).add(camera)
        sure, could = counting.identify(clip)
        for animal in animals:
            if animal in sure:
                found[animal].append((at, night, camera, clip))
            if animal in sure or animal in could or set(could) & set(counting.GENERIC):
                maybe[animal] = max(night, maybe.get(animal, night))

    with _lock:
        data = _read()
        changed = False
        for animal, night in maybe.items():
            # Remembered, so that deleting its clips doesn't look like the
            # animal staying away.
            if str(data["latest"].get(animal) or "") < night.isoformat():
                data["latest"][animal] = night.isoformat()
                changed = True
        if changed:
            _write(data)

    out, stop_all = {}, _busy()
    blocked = _blocked()
    for animal in animals:
        clips = sorted(found[animal], key=lambda c: c[0])
        last = clips[-1] if clips else None
        latest = data["latest"].get(animal)
        # Where and when to have looked: as it was before it stopped.
        recent = [c for c in clips if (last[1] - c[1]).days < HISTORY_NIGHTS] if last else []
        cameras, hours = {c[2] for c in recent}, {c[0].hour for c in recent}
        nights, stopped = 0, "seen"
        night = tonight - timedelta(days=1)
        while last and (not latest or night.isoformat() > latest):
            if untagged.get(night, set()) & cameras:
                stopped = "untagged"
                break
            if not _watched(data, night, cameras, hours):
                stopped = "not_watched"
                break
            nights += 1
            night -= timedelta(days=1)
        seen = len({c[1] for c in clips if 0 <= (night - c[1]).days < HISTORY_NIGHTS})
        out[animal] = {
            "nights": nights, "seen": seen, "latest": latest, "stopped": stopped,
            "last": None if last is None else {
                "camera": str(last[3].get("camera") or "").strip(),
                "time": last[3].get("timestamp"), "night": last[1].isoformat()},
            "ready": seen >= MIN_SEEN and not stop_all and animal not in blocked}
    return out


def civil(now: float) -> bool:
    return CIVIL_FROM <= datetime.fromtimestamp(now).hour < CIVIL_UNTIL


def look(now: float | None = None) -> int:
    """Raise an event for each absence someone should hear about. Returns
    how many."""
    now = time.time() if now is None else now
    if not civil(now):
        return 0
    wanting = []
    for user in _users():
        settings = people.get_settings(user["id"])
        rule = _rule(settings)
        if rule and channels.for_person(user, settings) and not settings_store.in_quiet_hours(
                settings["quiet_hours"], datetime.fromtimestamp(now)):
            wanting.append((user, rule))
    if not wanting:
        return 0
    known = assess(sorted({a for _u, r in wanting for a in r["animals"]}), now)
    raised = 0
    with state._lock:
        st = state.load()
        for user, rule in wanting:
            told = st["absence_told"].setdefault(user["id"], {})
            for animal in rule["animals"]:
                it = known[animal]
                if not it["ready"] or it["nights"] < rule["nights"]:
                    continue
                # Told again only after it has certainly been back.
                if it["last"]["night"] <= str(told.get(animal) or ""):
                    continue
                told[animal] = it["latest"]
                event = state.add_event(st, "", "absence", *_words(animal, it))
                event["for"] = user["id"]
                raised += 1
        if raised:      # what was told and the event in one write
            state.save(st)
    if raised:
        from . import delivery
        delivery.wake()
    return raised


def _words(animal: str, it: dict) -> tuple[str, str]:
    from . import delivery
    at = delivery.when(it["last"]["time"]).astimezone()
    return (f"No {animal} clips for {it['nights']} nights",
            f"The last certain one was at {it['last']['camera']} on "
            f"{at.day} {at:%b %y}, {at:%I:%M %p}.".replace(", 0", ", "))


def overview(user_id: str, now: float | None = None) -> dict:
    """For the settings page: how things stand for each chosen animal."""
    rule = people.get_settings(user_id)["unusual"]["absence"]
    known = assess(rule["animals"], now) if _clips is not None else {}
    return {"min_seen": MIN_SEEN, "of_nights": HISTORY_NIGHTS, "tagging": _busy(),
            "animals": [{"animal": a, **known[a], "blocked": a in _blocked()}
                        for a in rule["animals"] if a in known]}
