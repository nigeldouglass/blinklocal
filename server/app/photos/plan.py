"""When a photo is due. Pure: the clock is always passed in.

Times are chosen as clock times at home, so a day's photos are worked out
in local time and compared as moments in UTC. That is what keeps them right
when the clocks change: a time that does not exist in spring moves on an
hour, and the hour that happens twice in autumn has one photo.
"""

import datetime as dt

UTC = dt.timezone.utc
EVERY = ("off", "1", "2", "4", "6", "day")
# A photo can be a little late, because cameras take turns and give way to
# live view. After this it is skipped, so photos never pile up.
LATE = dt.timedelta(minutes=25)


def minutes(text):
    hour, minute = text.split(":")
    return int(hour) * 60 + int(minute)


def offsets(cfg):
    """Minutes after midnight for each photo of a day. They can run past
    24 hours when the hours chosen go over midnight."""
    every = cfg.get("every", "off")
    if every == "off":
        return []
    if every == "day":
        return [minutes(cfg.get("at") or "12:00")]
    start = minutes(cfg.get("from") or "00:00")
    end = minutes(cfg.get("to") or "23:59")
    if end < start:
        end += 24 * 60
    return list(range(start, end + 1, int(every) * 60))


def per_day(cfg):
    return len(offsets(cfg))


def _moment(day, minute):
    """The UTC moment of a clock time at home."""
    day += dt.timedelta(days=minute // 1440)
    minute %= 1440
    local = dt.datetime(day.year, day.month, day.day, minute // 60, minute % 60)
    return local.astimezone(UTC)


def slots(cfg, day):
    return sorted({_moment(day, m) for m in offsets(cfg)})


def _around(cfg, now, before, after):
    today = now.astimezone().date()
    return sorted({s for n in range(-before, after + 1)
                   for s in slots(cfg, today + dt.timedelta(days=n))})


def due(cfg, now, handled=None, since=None):
    """The one photo to take now, or None. Only the newest counts: photos
    missed while the server was off are not made up for."""
    past = [s for s in _around(cfg, now, 1, 0) if s <= now]
    if not past:
        return None
    slot = past[-1]
    if now - slot > LATE or (handled and slot <= handled) \
            or (since and slot <= since):
        return None
    return slot


def upcoming(cfg, now):
    """The next photo after now, or None when it is off."""
    return next((s for s in _around(cfg, now, 1, 2) if s > now), None)
