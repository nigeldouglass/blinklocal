"""Turning tagged clips into visits.

A camera records a new clip each time something moves, so ten clips can
be one hedgehog having its supper. Clips of the same animal on the same
camera are one visit when each starts within GAP of the one before.

A diary day runs from noon to noon and carries the date it began on, so
a night is never split at midnight. All times here are local.
"""

import datetime

GAP = datetime.timedelta(minutes=10)
NOON = datetime.timedelta(hours=12)

# The same animals as ANIMALS in static/js/views.js.
GENERIC = ("animal", "pet", "rodent")
ANIMALS = ("dog", "cat", "hedgehog", "fox", "badger", "squirrel", "deer",
           "rabbit", "possum", "porcupine", "frog", "bird", "rat", "mouse")
# Tags the AI has used that can't be right in a British garden. They
# count only when a person added them.
NOT_HERE = ("possum", "porcupine")
UNSURE = "unsure"

# A trend from less than this would mostly be chance.
TREND_WEEKS = 4
TREND_VISITS = 12


def identify(clip):
    """(animals, maybe) for one clip.

    animals: what to count it as, [] when no animal was seen. A person's
    own tags settle it, and can name several. The AI's tags count only
    when they agree on one animal; otherwise the clip is "unsure" and
    maybe lists what it could be.
    """
    tags = {str(t).strip().lower() for t in clip.get("tags") or []}
    origins = clip.get("tag_origins") or {}
    known = [a for a in ANIMALS if a in tags]
    mine = [a for a in known if origins.get(a) == "user"]
    if mine:
        return mine, []
    likely = [a for a in known if a not in NOT_HERE]
    if len(likely) == 1:
        return likely, []
    if likely:
        return [UNSURE], likely
    if known:
        return [UNSURE], known
    generic = [g for g in GENERIC if g in tags]
    if "rodent" in generic:
        return [UNSURE], ["rodent"]
    return ([UNSURE], ["animal"]) if generic else ([], [])


def local_time(timestamp):
    """A clip's UTC time as naive local time, None when unreadable."""
    try:
        when = datetime.datetime.fromisoformat(
            str(timestamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when.astimezone().replace(tzinfo=None)


def night_of(when):
    """The date of the diary day a local time falls in."""
    return (when - NOON).date()


def find_visits(clips):
    """Every visit, oldest first."""
    timed = []
    for clip in clips:
        when = local_time(clip.get("timestamp"))
        if when is not None:
            timed.append((when, str(clip.get("id")), clip))
    timed.sort(key=lambda t: t[:2])
    out, latest = [], {}
    for when, clip_id, clip in timed:
        camera = str(clip.get("camera") or "").strip() or "Unknown camera"
        animals, maybe = identify(clip)
        for animal in animals:
            visit = latest.get((camera, animal))
            if visit is None or when - visit["last"] > GAP:
                visit = {"animal": animal, "camera": camera, "start": when,
                         "clips": [], "maybe": []}
                latest[(camera, animal)] = visit
                out.append(visit)
            visit["last"] = when
            visit["clips"].append({"id": clip_id, "time": when})
            visit["maybe"] += [m for m in maybe if m not in visit["maybe"]]
    return out


def _hours(visits):
    hours = [0] * 24
    for v in visits:
        hours[v["start"].hour] += 1
    return hours


def _cameras(visits):
    counts, last = {}, {}
    for v in visits:
        counts[v["camera"]] = counts.get(v["camera"], 0) + 1
        last[v["camera"]] = max(v["last"], last.get(v["camera"], v["last"]))
    return [{"name": n, "visits": c, "last": last[n].isoformat()}
            for n, c in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]


def _latest(visits):
    """The newest clip among some visits, for a picture and "last seen"."""
    if not visits:
        return None
    visit = max(visits, key=lambda v: v["last"])
    return {"clip": visit["clips"][-1]["id"], "camera": visit["camera"],
            "time": visit["last"].isoformat()}


def _nights(visits):
    """First and last visit of each night that had any, newest first."""
    nights = {}
    for v in visits:
        nights.setdefault(night_of(v["start"]), []).append(v)

    def brief(v):
        return {"time": v["start"].isoformat(), "animal": v["animal"],
                "camera": v["camera"], "clip": v["clips"][0]["id"]}

    return [{"night": day.isoformat(), "visits": len(vs),
             "first": brief(vs[0]), "last": brief(vs[-1])}
            for day, vs in sorted(nights.items(), reverse=True)]


def _trend(visits, start, end, tonight):
    """Visits per Monday-to-Sunday week, for the weeks that are wholly
    inside the period and finished."""
    counts = {}
    for v in visits:
        day = night_of(v["start"])
        monday = day - datetime.timedelta(days=day.weekday())
        counts[monday] = counts.get(monday, 0) + 1
    monday = start + datetime.timedelta(days=-start.weekday() % 7)
    last_day = min(end, tonight - datetime.timedelta(days=1))
    weeks = []
    while monday + datetime.timedelta(days=6) <= last_day:
        weeks.append({"start": monday.isoformat(),
                      "end": (monday + datetime.timedelta(days=6)).isoformat(),
                      "visits": counts.get(monday, 0)})
        monday += datetime.timedelta(days=7)
    enough = (len(weeks) >= TREND_WEEKS
              and sum(w["visits"] for w in weeks) >= TREND_VISITS)
    return {"weeks": weeks if enough else [], "enough": enough,
            "full_weeks": len(weeks), "needs_weeks": TREND_WEEKS,
            "needs_visits": TREND_VISITS}


def _clip_count(visits):
    return len({c["id"] for v in visits for c in v["clips"]})


def diary(clips, days=None, start=None, end=None, animal=None, now=None):
    """The figures for a period. days counts back from the current diary
    day; start and end are inclusive dates and either can be left out.
    animal narrows everything to one animal ("unsure" included) and adds
    its list of visits."""
    clips = list(clips)
    now = now or datetime.datetime.now()
    tonight = night_of(now)
    known = [t for t in (local_time(c.get("timestamp")) for c in clips) if t]
    first_night = min((night_of(t) for t in known), default=tonight)
    if start and end and start > end:
        start, end = end, start
    if days:
        start, end = tonight - datetime.timedelta(days=days - 1), tonight
    end = max(min(end or tonight, tonight), first_night)
    start = min(max(start or first_night, first_night), end)

    def inside(day):
        return start <= day <= end

    visits = [v for v in find_visits(clips) if inside(night_of(v["start"]))]
    named = [v for v in visits if v["animal"] != UNSURE]
    unsure = [v for v in visits if v["animal"] == UNSURE]
    in_period = [c for c in clips
                 if (t := local_time(c.get("timestamp"))) and inside(night_of(t))]
    by_animal = {}
    for v in named:
        by_animal.setdefault(v["animal"], []).append(v)
    chosen = named if animal is None else [
        v for v in visits if v["animal"] == animal]
    out = {
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "first_night": first_night.isoformat(),
        "tonight": tonight.isoformat(),
        "gap_minutes": int(GAP.total_seconds() // 60),
        "clips": len(in_period),
        "untagged": sum(1 for c in in_period if not c.get("tags")),
        "animals": [
            {"animal": a, "visits": len(vs), "clips": _clip_count(vs),
             "hours": _hours(vs), "cameras": _cameras(vs),
             "latest": _latest(vs)}
            for a, vs in sorted(by_animal.items(),
                                key=lambda x: (-len(x[1]), x[0]))],
        "unsure": {"visits": len(unsure), "clips": _clip_count(unsure)},
        "visits": len(chosen),
        "hours": _hours(chosen),
        "cameras": _cameras(chosen),
        "nights": _nights(chosen),
        "trend": _trend(chosen, start, end, tonight),
    }
    if animal is not None:
        out["animal"] = animal
        out["visit_list"] = [
            {"camera": v["camera"], "night": night_of(v["start"]).isoformat(),
             "maybe": v["maybe"],
             "clips": [{"id": c["id"], "time": c["time"].isoformat()}
                       for c in v["clips"]]}
            for v in reversed(chosen)]
    return out
