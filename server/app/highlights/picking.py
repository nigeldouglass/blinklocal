"""Which clips go into a highlights video.

A day runs from midnight to midnight and a night from noon to noon, as
in the diary, both on the server's clock. Both take the best clips of any
kind; at night animals come first.

The AI's confidence number is not kept with a clip: tags it was unsure
of were dropped when the clip was tagged. What is kept is its sentence
about the clip, and that often settles the matter. "A static view with
no visible movement" on a clip tagged "hedgehog" means there is nothing
worth showing.
"""

import datetime
import re

from ..clips import services
from ..diary import counting

DAY, NIGHT = "day", "night"
# What an animal is worth beside a person (4) or a parcel (3.5). They are
# what most people look for overnight.
ANIMAL = {DAY: 3.0, NIGHT: 5.0}
KINDS = (DAY, NIGHT)
MIN_CLIPS = 3
MAX_CLIPS = 12
SHORTEST = 2            # seconds; anything shorter shows nothing

# The same words as PEOPLE and PARCELS in static/js/views.js.
PEOPLE = ("person", "people", "man", "woman", "child", "baby")
PARCELS = ("package", "delivery")
SAME = {
    "person": PEOPLE + ("someone", "figure", "men", "women", "children"),
    "package": PARCELS + ("parcel",),
    "rat": ("rat", "rodent"), "mouse": ("mouse", "rodent"),
}

NOTHING = re.compile(
    r"\b(no|without( any)?) ((visible|discernible|significant|apparent|clear|"
    r"specific|identifiable|noticeable|obvious|detectable) )*"
    r"((or|and) )?(movement|motion|activity|action|subjects?|animals?|people|"
    r"persons?|changes?|objects?)\b", re.I)
BLOCKED = re.compile(r"\b(obstruct\w*|blocked)\b", re.I)
DOUBTFUL = re.compile(r"\b(likely|possibly|perhaps|may be|appears to be|"
                      r"indistinct|unclear)\b", re.I)


def _words(tag):
    return SAME.get(tag, (tag,))


def _says(summary, tag):
    return any(re.search(rf"\b{re.escape(w)}s?\b", summary, re.I)
               for w in _words(tag))


def _subjects(clip, kind):
    """[(word, how much it matters, added by a person)]"""
    tags = [str(t).strip().lower() for t in clip.get("tags") or []]
    origins = clip.get("tag_origins") or {}
    out = []
    people = [t for t in tags if t in PEOPLE]
    if people:
        out.append(("person", 4.0,
                    any(origins.get(t) == "user" for t in people)))
    parcels = [t for t in tags if t in PARCELS]
    if parcels:
        out.append(("package", 3.5,
                    any(origins.get(t) == "user" for t in parcels)))
    animals, maybe = counting.identify(clip)
    mine = [a for a in animals if origins.get(a) == "user"]
    for animal in animals:
        if animal == counting.UNSURE:
            out.append((maybe[0], ANIMAL[kind] / 2, False))
        else:
            out.append((animal, ANIMAL[kind], animal in mine))
    known = set(PEOPLE + PARCELS + counting.ANIMALS + counting.GENERIC)
    out += [(t, 3.0, True) for t in tags
            if t not in known and origins.get(t) == "user"]
    return out


def worth(clip, kind):
    """(value, subject): how good a clip is for the video. 0 leaves it out."""
    summary = str(clip.get("ai_summary") or "")
    empty = bool(NOTHING.search(summary))
    best, subject = 0.0, ""
    for word, value, by_hand in _subjects(clip, kind):
        if not by_hand:
            said = _says(summary, word)
            if empty and not said:
                continue
            if summary and not said:
                value *= 0.6
            if empty or DOUBTFUL.search(summary):
                value *= 0.7
            if BLOCKED.search(summary):
                value *= 0.4
        if value > best:
            best, subject = value, word
    if clip.get("favourite") and (best or not empty):
        # A star counts without tags too, unless the AI's sentence says
        # there is nothing to see.
        best += 6.0
    return best, subject


def period(kind, day):
    """(start, end) of a day or night as naive local times."""
    start = datetime.datetime.combine(day, datetime.time())
    if kind == NIGHT:
        start += counting.NOON
    return start, start + datetime.timedelta(days=1)


def current(kind, now=None):
    """The date of the day or night going on now."""
    now = now or datetime.datetime.now()
    return counting.night_of(now) if kind == NIGHT else now.date()


def _date_of(kind, when):
    return counting.night_of(when) if kind == NIGHT else when.date()


def candidates(store, kind, day=None):
    """{date: [candidate]} for every day with clips worth showing, or
    only for one day. A candidate whose video is not on this server has
    "here" False and can't be used."""
    out = {}
    for clip in services.list_clips(store, limit=0)["clips"]:
        when = counting.local_time(clip.get("timestamp"))
        if when is None or (day and _date_of(kind, when) != day):
            continue
        value, subject = worth(clip, kind)
        if not value:
            continue
        try:
            seconds = float(clip.get("duration") or 0)
        except (TypeError, ValueError):
            seconds = 0.0
        if seconds and seconds < SHORTEST:
            continue
        out.setdefault(_date_of(kind, when), []).append({
            "id": str(clip["id"]), "camera": str(clip.get("camera") or "").strip()
            or "Unknown camera", "when": when, "value": value,
            "subject": subject, "here": bool(clip.get("cached"))})
    return out


def in_order(clips):
    """Best first, with each one counting against others like it: the
    same camera, the same animal, and most of all the same few minutes."""
    left = sorted(clips, key=lambda c: c["when"])
    chosen = []

    def now_worth(c):
        value = c["value"]
        same_camera = [p for p in chosen if p["camera"] == c["camera"]]
        value /= 1 + 0.5 * len(same_camera)
        value /= 1 + 0.3 * sum(p["subject"] == c["subject"] for p in chosen)
        if same_camera:
            gap = min(abs(p["when"] - c["when"]) for p in same_camera)
            if gap <= counting.GAP:
                value *= 0.3
        if chosen:
            gap = min(abs(p["when"] - c["when"]) for p in chosen)
            value *= 0.7 + 0.3 * min(1.0, gap.total_seconds() / 7200)
        return value

    while left:
        best = max(left, key=now_worth)
        left.remove(best)
        chosen.append(best)
    return chosen


def window(best, seconds, length):
    """Where a part starts, with a little of the run-up to the best
    moment. With nothing to go on, the middle."""
    length = min(length, seconds)
    start = (seconds - length) / 2 if best is None else best - 0.4 * length
    return round(max(0.0, min(start, seconds - length)), 2), round(length, 2)


def part_length(count):
    """About 50 seconds in all, in parts of 4 to 10 seconds."""
    return round(max(4.0, min(10.0, 50.0 / max(1, count))), 1)
