"""Deciding who hears about an event, when, and in what words.

The poller records an event; this module settles it for each person. For
a new clip it waits for the AI, so that the alert can say what was seen
and carry a picture. If the AI has not answered in AI_WAIT_SECONDS, a
person who wants to know about any movement gets a plain alert instead,
and nothing more about that clip.

What happened is kept in the event itself, under "people", and is written
before anything is sent. So a clip is never sent twice to one person, even
if the server restarts in between.

After an alert, the same camera stays quiet for that person for
QUIET_SECONDS, unless something more important turns up (subjects.RANK).
Other cameras that see movement at about the same time join the first
alert (nearby.py). What each person wants from each camera is in rules.py,
and the cameras they have paused in snooze.py.
"""

import asyncio
import logging
import os
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any

from ..account import store as accounts
from . import (channels, described, nearby, people, phones, rules, settings_store, snooze,
               state, subjects, unusual)

log = logging.getLogger("notifications.delivery")

AI_WAIT_SECONDS = float(os.environ.get("NOTIFICATIONS_AI_WAIT_SECONDS", "90"))
# For someone who only wants certain things: how long an answer from a
# slow AI is still worth sending. Its own retries take about 12 minutes.
AI_LATEST_SECONDS = 20 * 60
QUIET_SECONDS = float(os.environ.get("NOTIFICATIONS_QUIET_SECONDS", "300"))
# After this long (a server that was off overnight), it is old news.
TOO_OLD_SECONDS = 60 * 60
LOOK_SECONDS = 3
SEND_TIMEOUT = 30
TIDY_SECONDS = 600
# A person seen in the hours someone asked about gets through after a
# person seen just before them.
ODD_HOURS_RANK = 5
# And so does something they described in their own words.
DESCRIBED_RANK = 4

_task: asyncio.Task | None = None
_loop: asyncio.AbstractEventLoop | None = None
_wake: asyncio.Event | None = None
_clips = None


# ---------------------------------------------------------------- running

def start(clip_store=None) -> None:
    global _task, _loop, _wake, _clips
    _clips = clip_store
    if _task is not None and not _task.done():
        return
    _loop, _wake = asyncio.get_running_loop(), asyncio.Event()
    _task = asyncio.create_task(_run(), name="alert-delivery")


async def stop() -> None:
    global _task, _loop, _wake
    task, _task, _loop, _wake = _task, None, None, None
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def wake() -> None:
    """Look at the waiting events now. Safe from any thread."""
    loop, event = _loop, _wake
    if loop is not None and event is not None and not loop.is_closed():
        loop.call_soon_threadsafe(event.set)


async def _run() -> None:
    wake_event, tidy_at = _wake, 0.0
    while True:
        waiting = False
        try:
            waiting = await run_due()
            if time.monotonic() >= tidy_at:
                tidy_at = time.monotonic() + TIDY_SECONDS
                users = accounts.list_users()
                if users:  # none at all means the list could not be read
                    await phones.forget_missing({u["id"] for u in users})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad event must not stop alerts
            log.exception("could not work through the alerts")
        try:
            await asyncio.wait_for(wake_event.wait(),
                                   LOOK_SECONDS if waiting else 30)
        except asyncio.TimeoutError:
            pass
        wake_event.clear()


async def run_due(now: float | None = None) -> bool:
    """Settle what can be settled. True while an event is still waiting."""
    now = time.time() if now is None else now
    jobs, waiting = [], False
    with state._lock:  # short: file reads and one write, nothing awaited
        st = state.load()
        due = [e for e in st["events"] if e.get("waiting")]
        if not due:
            return False
        everyone = [accounts.public_user(u) for u in accounts.list_users()
                    if not u.get("disabled")]
        choices = {u["id"]: people.get_settings(u["id"]) for u in everyone}
        snoozes = {u["id"]: snooze.stored(u["id"]) for u in everyone}
        for event in sorted(due, key=lambda e: str(e.get("time"))):
            info = _look_up(event, now)
            left = False
            for user in everyone:
                uid = user["id"]
                if uid in event["people"]:
                    continue
                verdict = _decide(event, info, user, choices[uid], st, now,
                                  snoozes[uid])
                if verdict is None:
                    left = True
                    continue
                if verdict["status"] == "sending":
                    verdict = _plan(jobs, event, info, user, choices[uid],
                                    verdict, st)
                event["people"][uid] = {"status": verdict["status"]}
            event["waiting"] = left
            waiting = waiting or left
        state.save(st)
    if jobs:
        results = await asyncio.gather(*(
            _send(job["user"], job["settings"], job["alert"], job["through"])
            for job in jobs))
        with state._lock:
            st = state.load()
            for job, result in zip(jobs, results):
                _note_result(st, job, result)
            state.save(st)
    return waiting


def _plan(jobs: list, event: dict, info: dict, user: dict, settings: dict,
          verdict: dict, st: dict) -> dict:
    """Add an alert to jobs, or join this event to one that several
    cameras share. Returns the verdict to keep."""
    uid, camera = user["id"], _name(event["camera"])
    sent, before = st["last_sent"].setdefault(uid, {}), {}

    def quiet_from_now():
        before[camera] = sent.get(camera)
        sent[camera] = {"time": event["time"], "rank": verdict["rank"]}

    if event["type"] != "motion":
        jobs.append({"events": [event], "user": user, "settings": settings,
                     "alert": _alert(event, info, user, verdict),
                     "before": before, "through": None, "group": None})
        return verdict

    group = st["groups"].get(uid)
    if settings["group_nearby"] and nearby.fits(group, event, verdict["rank"], when):
        job = next((j for j in jobs if j["user"]["id"] == uid
                    and j["group"] == group["id"]), None)
        through = nearby.replacing(user, settings)
        if job is None and group.get("sent") and not through:
            # Its camera has not been named to them, so its next clip is
            # not held back for the usual quiet time.
            return _skip("nearby")
        if job is not None or group.get("sent"):
            quiet_from_now()
            group["items"].append(nearby.item(event, verdict))
            if job is not None:     # not sent yet: put both in it
                job["events"].append(event)
                job["before"].update({c: b for c, b in before.items()
                                      if c not in job["before"]})
                job["alert"] = {**_group_alert(group, user),
                                "priority": job["alert"]["priority"],
                                "update": job["alert"]["update"]}
            else:
                jobs.append({"events": [event], "user": user, "settings": settings,
                             "alert": {**_group_alert(group, user), "update": True,
                                       "priority": 2},
                             "before": before, "through": through,
                             "group": group["id"], "new": False})
            return verdict

    quiet_from_now()
    alert = _alert(event, info, user, verdict)
    if settings["group_nearby"]:
        st["groups"][uid] = nearby.new(event, verdict)
        alert["thread"] = event["id"]
    jobs.append({"events": [event], "user": user, "settings": settings,
                 "alert": alert, "before": before, "through": None,
                 "group": event["id"] if settings["group_nearby"] else None,
                 "new": True, "group_before": group})
    return verdict


async def _send(user: dict, settings: dict, alert: dict,
                through: list | None = None) -> dict[str, str | None]:
    """Send through each of the person's channels, or only those given.
    One that fails does not hold up the others. Returns channel -> None,
    or why it failed."""
    chosen = channels.for_person(user, settings) if through is None else through

    async def one(channel) -> str | None:
        try:
            await asyncio.wait_for(channel.send(dict(alert), dict(user)), SEND_TIMEOUT)
            return None
        except asyncio.TimeoutError:
            detail = f"{channel.label} took too long to answer."
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            detail = str(exc) or type(exc).__name__
        log.warning("alert '%s' not sent through %s: %s",
                    alert["title"], channel.name, detail)
        return detail

    answers = await asyncio.gather(*(one(c) for c in chosen))
    return {c.name: a for c, a in zip(chosen, answers)}


def _note_result(st: dict, job: dict, result: dict) -> None:
    uid = job["user"]["id"]
    sent = any(why is None for why in result.values())
    ids = {e["id"] for e in job["events"]}
    for saved in st["events"]:
        if saved.get("id") in ids:
            saved.setdefault("people", {})[uid] = {
                "status": "sent" if sent else "failed",
                "channels": {n: "failed" if why else "sent"
                             for n, why in result.items()}}
    note_failures(st, uid, result)
    group = st["groups"].get(uid)
    if job["group"] and job["new"] and group and group.get("id") == job["group"]:
        if sent:
            group["sent"] = True
        elif job["group_before"]:
            st["groups"][uid] = job["group_before"]
        else:
            st["groups"].pop(uid)
    if sent:
        return
    # Nothing arrived, so the next clip should not be held back.
    mine = st["last_sent"].get(uid, {})
    times = {e["time"] for e in job["events"]}
    for camera, before in job["before"].items():
        if (mine.get(camera) or {}).get("time") in times:
            mine.pop(camera)
            if before:
                mine[camera] = before


def note_failures(st: dict, uid: str, result: dict) -> None:
    mine = st["failures"].setdefault(uid, {})
    for name, why in result.items():
        if why is None:
            mine.pop(name, None)
        else:
            mine[name] = {"detail": why[:300], "time": datetime.now(
                timezone.utc).isoformat(timespec="seconds")}


async def send_test(user: dict) -> dict[str, str | None]:
    """A test alert through each of this person's channels."""
    newest = next((c for c in _all_clips() if c.get("thumbnail_cached")
                   and _picture(c["id"])), None)
    result = await _send(user, people.get_settings(user["id"]), channels.alert(
        kind="test", title="Test alert",
        message="Alerts reach this phone." + (
            " The picture is from the latest clip." if newest else ""),
        picture_path=_picture(newest["id"]) if newest else None,
        url=link(user["id"])))
    with state._lock:
        st = state.load()
        note_failures(st, user["id"], result)
        state.save(st)
    return result


# ---------------------------------------------------------------- deciding

def _skip(reason: str) -> dict:
    return {"status": reason}


def _decide(event: dict, info: dict, user: dict, mine: dict, st: dict,
            now: float, snoozes: dict) -> dict | None:
    """What to do for one person, or None to wait a little longer."""
    if not mine["enabled"]:
        return _skip("off")
    if _name(event["camera"]) in {_name(c) for c in mine["muted_cameras"]}:
        return _skip("camera_off")
    kind = event["type"]
    at = when(event.get("clip_time") or event["time"])
    if kind == "motion" and snooze.covers(snoozes, event["camera"], now,
                                          at.timestamp() if at else None):
        return _skip("snoozed")
    if kind in ("armed", "low_battery"):
        if not mine[kind]:
            return _skip("not_chosen")
    elif kind == "absence":
        if event.get("for") != user["id"] or not mine["unusual"]["absence"]["enabled"]:
            return _skip("not_chosen")
        if now - float(event.get("noted_at") or 0) > 24 * 3600:
            return _skip("too_old")
    elif kind == "morning":
        if event.get("for") != user["id"] or not mine["morning"]["enabled"]:
            return _skip("not_chosen")
        if now - float(event.get("noted_at") or 0) > 4 * 3600:
            return _skip("too_old")
    elif kind != "motion" and user.get("role") != "admin":
        # Raised by another part of the app about the system itself.
        return _skip("not_chosen")
    if not channels.for_person(user, mine):
        return _skip("no_channel")
    quiet = settings_store.in_quiet_hours(mine["quiet_hours"],
                                          datetime.fromtimestamp(now))
    if kind == "absence":
        # Told once, so it waits for a better hour rather than being lost.
        # Only a restart gets it here at a bad one.
        return None if quiet or not unusual.civil(now) else {
            "status": "sending", "rank": 0, "seen": None}
    if kind == "morning":
        return None if quiet else {"status": "sending", "rank": 0, "seen": None}
    odd = kind == "motion" and rules.odd_hours(mine, event["camera"], at)
    allowed = odd and mine["unusual"]["person"]["in_quiet_hours"]
    if allowed and not quiet:
        # Waiting for the AI must not turn a quiet clip into a loud one
        # because the quiet hours ended meanwhile.
        quiet = settings_store.in_quiet_hours(
            mine["quiet_hours"], datetime.fromtimestamp(event.get("noted_at") or now))
    if quiet and not allowed:
        return _skip("quiet_hours")
    if kind != "motion":
        return {"status": "sending", "rank": 0, "seen": None}
    if info["age"] > TOO_OLD_SECONDS:
        return _skip("too_old")

    seen = None
    about, wanted = rules.choice(mine, event["camera"])
    if info["tagged"]:
        odd = odd and subjects.seen(info["tags"], ["person"]) is not None
        if quiet and not odd:
            return _skip("quiet_hours")
        chosen = wanted if about == "chosen" else None
        if odd and chosen is not None:
            chosen = ["person", *chosen]
        seen = subjects.seen(info["tags"], chosen)
        if not quiet and mine["described"]["enabled"] and mine["described"]["texts"]:
            fits = described.look(event, info, mine["described"]["texts"])
            # Someone who gets this clip anyway isn't kept waiting for long.
            if fits is None and info["waited"] < (
                    AI_LATEST_SECONDS if chosen is not None and seen is None
                    else AI_WAIT_SECONDS):
                return None
            if fits:
                seen = {"group": seen["group"] if seen else None,
                        "label": fits[0][:1].upper() + fits[0][1:],
                        "rank": DESCRIBED_RANK}
        if chosen is not None and seen is None:
            return _skip("not_chosen")
    elif quiet and not (info["ai_coming"] and info["waited"] < AI_LATEST_SECONDS):
        return _skip("quiet_hours")
    elif not quiet and (about == "any" or mine["unsure"]):
        # Nothing more to wait for, or out of time: send what is known.
        settled = not info["ai_coming"] and (info["picture"] or not info["copy_coming"])
        if not settled and info["waited"] < AI_WAIT_SECONDS:
            return None
    elif not info["ai_coming"] or info["waited"] >= AI_LATEST_SECONDS:
        return _skip("not_checked")
    else:
        return None

    odd = bool(odd and info["tagged"])
    rank = ODD_HOURS_RANK if odd else seen["rank"] if seen else 0
    last = st["last_sent"].get(user["id"], {}).get(_name(event["camera"]))
    if last and rank <= last.get("rank", 0):
        this, that = when(event["time"]), when(last.get("time"))
        if this and that and abs((this - that).total_seconds()) < QUIET_SECONDS:
            return _skip("grouped")
    return {"status": "sending", "rank": rank, "seen": seen, "odd": odd}


def _name(camera) -> str:
    return str(camera or "").strip().lower()


def when(iso) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(iso))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def clock(moment: datetime) -> str:
    """6:05 PM, with the date when it was not today."""
    local = moment.astimezone()
    text = local.strftime("%I:%M %p").lstrip("0").upper()
    if local.date() != datetime.now().date():
        text += f", {local.day} {local.strftime('%b %y')}"
    return text


# ---------------------------------------------------------------- the clip

def _all_clips() -> list[dict]:
    try:
        clips = _clips.all_clips() if _clips is not None else []
    except Exception:  # noqa: BLE001 - an alert can go without its clip
        log.exception("could not read the clip list")
        return []
    return sorted(clips, key=lambda c: str(c.get("timestamp") or ""), reverse=True)


def find_clip(camera, clip_time) -> dict | None:
    """The clip a camera recorded at clip_time. Blink's two lists of
    clips can differ by a second."""
    at = when(clip_time)
    if at is None:
        return None
    best = None
    for clip in _all_clips():
        other = when(clip.get("timestamp"))
        if other is None or _name(clip.get("camera")) != _name(camera):
            continue
        gap = abs((other - at).total_seconds())
        if gap <= 2 and (best is None or gap < best[0]):
            best = (gap, clip)
    return best[1] if best else None


def _picture(clip_id) -> str | None:
    if _clips is None or not clip_id:
        return None
    try:
        path = _clips.thumb_path(clip_id)
    except Exception:  # noqa: BLE001 - an id that is not safe as a file name
        return None
    return str(path) if os.path.exists(path) and os.path.getsize(path) else None


def _look_up(event: dict, now: float) -> dict[str, Any]:
    """What is known about an event's clip now. Fills in the event's
    clip_id, title and body as they become known."""
    info = {"tagged": False, "tags": None, "summary": "", "picture": None,
            "ai_coming": False, "copy_coming": False,
            "waited": now - float(event.get("noted_at") or 0), "age": 0.0}
    if event["type"] == "morning":
        info["picture"] = _picture(event.get("clip_id"))
    if event["type"] != "motion":
        return info
    at = when(event.get("clip_time") or event.get("time"))
    if at is not None:
        info["age"] = now - at.timestamp()
    clip = None
    if event.get("clip_time"):
        clip = find_clip(event["camera"], event["clip_time"])
    if clip is None:
        # Not on the drive's list yet. It normally is within seconds.
        info["copy_coming"] = _copies_clips(event["camera"])
        info["ai_coming"] = info["copy_coming"] and _tags_clips()
        return info
    event["clip_id"] = clip["id"]
    info["picture"] = _picture(clip["id"])
    info["copy_coming"] = (clip.get("state") not in ("done", "failed")
                           and _copies_clips(event["camera"]))
    record = _ai_record(clip["id"])
    if record is not None:
        info.update(tagged=True, tags=list(record.get("tags") or []),
                    summary=str(record.get("summary") or "").strip())
        describe(event, info["tags"], info["summary"])
    else:
        info["ai_coming"] = _tags_clips() and (
            info["copy_coming"] or clip.get("state") == "done")
        if (info["copy_coming"] and clip.get("state") == "indexed"
                and info["age"] < TOO_OLD_SECONDS):
            # The recorder would queue it within a minute. Going first
            # leaves the AI more of AI_WAIT_SECONDS.
            _clips.enqueue(clip["id"])
    return info


def _ai_record(clip_id) -> dict | None:
    from ..ai import service
    record = service.get_record(clip_id)
    # tagged_at: the AI looked, even if it found nothing worth a tag.
    done = isinstance(record, dict) and (record.get("tagged_at") or record.get("tags"))
    return record if done else None


def _tags_clips() -> bool:
    """Whether the AI looks at new clips by itself (see ai/autotag.py)."""
    try:
        from ..ai import service, store
        settings = store.load_settings()
        return bool(settings.get("auto_tag_new_clips", True)
                    and service.effective_mode(settings) != "mock")
    except Exception:  # noqa: BLE001 - then there is nothing to wait for
        return False


def _copies_clips(camera) -> bool:
    """Whether new clips from this camera are copied to this server by
    themselves (see recording/scheduler.py)."""
    if _clips is None:
        return False
    try:
        from ..recording.settings_store import RecordingSettingsStore
        auto = RecordingSettingsStore().load().get("auto_cache") or {}
        only = {_name(c) for c in auto.get("cameras") or []}
        return bool(auto.get("enabled")) and (not only or _name(camera) in only)
    except Exception:  # noqa: BLE001
        return False


def describe(event: dict, tags, summary: str) -> None:
    """Put what the AI saw into the event, for the list of recent ones."""
    seen = subjects.seen(tags)
    if seen:
        event["category"] = seen["group"]
        event["title"] = f"{seen['label']} at {event['camera']}"
    if summary:
        event["body"] = summary


# ---------------------------------------------------------------- wording

def link(user_id: str, clip_id=None, page: str = "") -> str | None:
    """Opens the clip at the address this person uses for the app, so
    that they are already signed in there."""
    base = (people.get_extra(user_id, "origin")
            or os.environ.get("APP_URL", "").strip() or "").rstrip("/")
    if not base:
        return None
    return base + "/" + (f"#/clip/{urllib.parse.quote(str(clip_id), safe='')}"
                         if clip_id else page)


def _group_alert(group: dict, user: dict) -> dict[str, Any]:
    """One alert that names every camera in the group, with the first
    clip's picture and link."""
    return channels.alert(
        kind="motion", title=nearby.title(group),
        message=nearby.message(group, clock, when),
        camera=group["camera"], camera_id=group.get("camera_id"),
        clip_id=group.get("clip_id"), clip_time=group.get("clip_time"),
        picture_path=_picture(group.get("clip_id")),
        url=link(user["id"], group.get("clip_id")), thread=group["id"])


def _alert(event: dict, info: dict, user: dict, verdict: dict) -> dict[str, Any]:
    title, message = event["title"], event["body"]
    if event["type"] == "motion":
        seen = verdict["seen"]
        title = f"{seen['label'] if seen else 'Motion'} at {event['camera']}"
        at = when(event.get("clip_time"))
        if verdict.get("odd") and at:
            title += f", {clock(at)}"
        if info["summary"]:
            message = info["summary"] + (f"\n{clock(at)}" if at else "")
        elif at:
            message = f"{'Seen' if seen else 'Motion'} at {clock(at)}."
        else:
            message = "Motion detected by the camera."
    return channels.alert(
        kind=event["type"], title=title, message=message,
        camera=event["camera"] or None, camera_id=event.get("camera_id"),
        clip_id=event.get("clip_id"), clip_time=event.get("clip_time"),
        tags=info["tags"], summary=info["summary"] or None,
        picture_path=info["picture"],
        url=link(user["id"], page=event["page"]) if event.get("page") else
        link(user["id"], event.get("clip_id"),
             {state.SYSTEM: "#/settings/health", "absence": "#/diary"}.get(
                 event["type"], "")),
        priority=4 if event["type"] == "low_battery" or verdict.get("odd") else 3)
