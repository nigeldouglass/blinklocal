"""Counting clips the AI looked at and found nothing in.

Every clip is one of these, so the counts always add up to the total:

  empty     the AI looked, and only scenery is left in the tags
  found     the AI looked, and something else is tagged
  waiting   the AI has not looked at it yet
  failed    it could not be copied from the drive, or the AI gave up on it
  live      a person recorded it from the live view

Only empty and found clips say anything about a camera, so the share is
empty / (empty + found). Days are local calendar days.
"""

import collections
import datetime

from ..ai.store import DEFAULT_BLOCKED
from ..diary.counting import ANIMALS, GENERIC, local_time

KINDS = ("empty", "found", "waiting", "failed", "live")

BLOCKED_VIEW, WIND = "obstruction", "wind"
# Tags that describe the picture or why nothing could be seen. A tag that
# is not known to be scenery counts as something found.
SCENERY = {t.lower() for t in DEFAULT_BLOCKED} | {
    BLOCKED_VIEW, WIND, "motion", "movement"}
SUBJECTS = set(ANIMALS + GENERIC) | {
    "person", "people", "man", "woman", "child", "baby", "package",
    "delivery", "vehicle"}

# Under this many clips one more or fewer moves the share too far.
ENOUGH = 20
# A suggestion needs at least this many empty clips behind it, and this
# share of the camera's clips to be empty.
ADVICE_CLIPS = 10
ADVICE_SHARE = 0.3
# Empty clips bunched into this many hours point at one cause.
BUNCH_HOURS = 4


def _tags(clip, record):
    return ({str(t).strip().lower() for t in (record or {}).get("tags") or []}
            | {str(t).strip().lower() for t in clip.get("tags") or []}) - {""}


def kind_of(clip, record, gave_up=False, scenery=SCENERY):
    """Which of KINDS a clip is. record is its AI record, or None."""
    if clip.get("source") == "live" or clip.get("event") == "Live view":
        return "live"
    record = record or {}
    # A dry run without an AI server makes its tags up.
    if record.get("tagged_at") and record.get("mode") != "mock":
        origins = {str(k).strip().lower(): v
                   for k, v in (record.get("tag_origins") or {}).items()}
        seen = {t for t in _tags(clip, record)
                if t not in scenery or origins.get(t) == "user"}
        return "found" if seen else "empty"
    if gave_up or clip.get("state") == "failed":
        return "failed"
    return "waiting"


def _total(clips, key):
    """(sum, how many clips don't have the figure)."""
    known = [c[key] for c in clips
             if isinstance(c.get(key), (int, float)) and c[key] > 0]
    return round(sum(known)), len(clips) - len(known)


def _bunch(hours, others):
    """The BUNCH_HOURS that hold most of the empty clips, as {start, end,
    clips}, or None when they are spread out or simply follow the hours
    the camera is busy anyway."""
    total, best = sum(hours), None
    for start in range(24):
        n = sum(hours[(start + i) % 24] for i in range(BUNCH_HOURS))
        if best is None or n > best[1]:
            best = (start, n)
    if total < ADVICE_CLIPS or best[1] < 0.6 * total:
        return None
    rest = sum(others)
    same = sum(others[(best[0] + i) % 24] for i in range(BUNCH_HOURS))
    if rest and best[1] / total < same / rest + 0.2:
        return None
    return {"start": best[0], "end": (best[0] + BUNCH_HOURS) % 24, "clips": best[1]}


def _advice(row, bunch, by_day):
    """What the figures point to, the likeliest cause first. The page has
    the words for each."""
    empty = row["counts"]["empty"]
    if not row["enough"] or empty < ADVICE_CLIPS or row["share"] < ADVICE_SHARE:
        return []
    out = []
    if row["blocked"] >= empty / 2:
        out.append({"id": "blocked", "clips": row["blocked"]})
    if row["wind"] >= max(5, empty / 5):
        out.append({"id": "wind", "clips": row["wind"]})
    day, n = max(by_day.items(), key=lambda x: x[1])
    if n >= 0.6 * empty and empty - n < ADVICE_CLIPS:
        # One bad night says nothing about how the camera is set up.
        out.append({"id": "one_day", "day": day.isoformat(), "clips": n})
        return out
    if bunch:
        out.append({"id": "hours", **bunch})
    out.append({"id": "sensitivity", "clips": empty,
                "found": row["counts"]["found"]})
    return out


def _camera(name, clips):
    by = {k: [c for c in clips if c["kind"] == k] for k in KINDS}
    empty, judged = by["empty"], len(by["empty"]) + len(by["found"])
    seconds, no_length = _total(empty, "duration")
    size, no_size = _total(empty, "size")
    hours = [[] for _ in range(24)]
    busy = [0] * 24
    for c in empty:
        hours[c["when"].hour].append(c["id"])
    for c in by["found"]:
        busy[c["when"].hour] += 1
    row = {
        "camera": name, "clips": len(clips),
        "counts": {k: len(v) for k, v in by.items()},
        "judged": judged, "enough": judged >= ENOUGH,
        "share": round(len(empty) / judged, 4) if judged >= ENOUGH else None,
        "seconds": seconds, "no_length": no_length,
        "bytes": size, "no_size": no_size,
        "blocked": sum(BLOCKED_VIEW in c["all_tags"] for c in empty),
        "wind": sum(WIND in c["all_tags"] for c in empty),
        "ids": {k: [c["id"] for c in v] for k, v in by.items()},
        "hours": hours,
    }
    by_day = collections.Counter(c["when"].date() for c in empty)
    row["advice"] = _advice(row, _bunch([len(h) for h in hours], busy), by_day)
    return row


def report(clips, record_of, gave_up=(), scenery=(), days=None, start=None,
           end=None, today=None):
    """The figures for a period: days counts back from today; start and end
    are inclusive dates and either can be left out. record_of(id) gives a
    clip's AI record. scenery: more words the AI has been told not to use."""
    today = today or datetime.datetime.now().date()
    ignore = SCENERY | ({str(t).strip().lower() for t in scenery} - SUBJECTS)
    timed, undated = [], 0
    for clip in clips:
        when = local_time(clip.get("timestamp"))
        if when is None:
            undated += 1
        else:
            timed.append((when, clip))
    first = min((w.date() for w, _ in timed), default=today)
    if start and end and start > end:
        start, end = end, start
    if days:
        start, end = today - datetime.timedelta(days=days - 1), today
    end = max(min(end or today, today), first)
    start = min(max(start or first, first), end)

    cameras = {}
    for when, clip in timed:
        if not start <= when.date() <= end:
            continue
        clip_id = str(clip.get("id"))
        record = record_of(clip_id)
        record = record if isinstance(record, dict) else {}
        name = str(clip.get("camera") or "").strip() or "Unknown camera"
        cameras.setdefault(name, []).append({
            "id": clip_id, "when": when,
            "duration": clip.get("duration"), "size": clip.get("size"),
            "kind": kind_of(clip, record, clip_id in gave_up, ignore),
            "all_tags": _tags(clip, record)})
    rows = [_camera(n, c) for n, c in cameras.items()]
    # The worst first; cameras with too few clips to judge go last.
    rows.sort(key=lambda r: (not r["enough"], -(r["share"] or 0),
                             -r["counts"]["empty"], r["camera"].casefold()))
    return {
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "first_day": first.isoformat(), "today": today.isoformat(),
        "needs": ENOUGH, "undated": undated, "cameras": rows,
    }
