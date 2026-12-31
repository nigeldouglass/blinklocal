"""Watch-window matching for recording schedules.

Pure functions, no I/O, so they are easy to test at any hour.

A schedule is {camera, enabled, days, start, end}:
  days    weekdays 0 (Monday) to 6 (Sunday); empty or missing means
          every day
  start/end  "HH:MM". An end time earlier than the start means the
          window runs past midnight, e.g. 22:00 - 06:00 covers the
          evening and the small hours of the next morning.
"""

import datetime


def _minutes(text):
    hh, mm = text.split(":")
    return int(hh) * 60 + int(mm)


def in_window(start, end, when):
    """True when when.time() falls inside the start-end window,
    handling windows that run past midnight."""
    minutes = when.hour * 60 + when.minute
    start_m = _minutes(start)
    end_m = _minutes(end)
    if start_m <= end_m:
        return start_m <= minutes < end_m
    # Runs past midnight: covers [start, 24:00) and [00:00, end).
    return minutes >= start_m or minutes < end_m


def matches(schedule, when):
    """True when the camera's schedule is watching at this moment.
    Inactive schedules never match."""
    if not schedule.get("enabled", True):
        return False
    days = schedule.get("days") or []
    if days and when.weekday() not in days:
        return False
    start = schedule.get("start")
    end = schedule.get("end")
    if not start or not end:
        return False
    return in_window(start, end, when)


def camera_active(schedules, camera, when=None):
    """True when any enabled schedule for this camera matches now.
    when defaults to the current local time."""
    if when is None:
        when = datetime.datetime.now()
    for schedule in schedules or []:
        if schedule.get("camera") == camera and matches(schedule, when):
            return True
    return False
