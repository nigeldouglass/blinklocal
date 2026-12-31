"""Which weekly rule is due. Pure functions, no files and no Blink.

A rule is {id, enabled, target, days, time, armed, since}:
  target  "system" (the whole system) or "camera:<id>"
  days    weekdays 0 (Monday) to 6 (Sunday), at least one
  time    "HH:MM" on the server's clock (UK time)
  armed   True to arm, False to disarm
  since   when the rule was last changed, so that a rule made at 6 PM for
          5 PM waits for its next turn

When the clocks go forward, a time in the missing hour runs an hour
later by the clock (1:30 AM runs at 2:30 AM). When they go back, a time
in the repeated hour runs the first time only.
"""

import datetime as dt

# After a restart, the newest missed action still happens if it was due
# this recently. Anything older is left, because turning cameras on or
# off hours late would surprise people. It also ends retries.
RECENT_SECONDS = 3600


def _at(day: dt.date, time_text: str) -> float:
    """The moment a clock time falls on a day, as a timestamp."""
    hour, minute = time_text.split(":")
    return dt.datetime.combine(day, dt.time(int(hour), int(minute))).timestamp()


def _occurrences(rule: dict, first: dt.date, days: int):
    for n in range(days):
        day = first + dt.timedelta(days=n)
        if day.weekday() in rule["days"]:
            yield _at(day, rule["time"])


def due(schedule: dict, now: float, handled: dict) -> dict:
    """target -> (when, rule): the newest action whose time has come and
    that has not been dealt with. handled is target -> timestamp."""
    out = {}
    if not schedule.get("enabled"):
        return out
    start = dt.datetime.fromtimestamp(now).date() - dt.timedelta(days=7)
    for rule in schedule.get("rules", []):
        if not rule.get("enabled", True):
            continue
        target = rule["target"]
        after = max(rule.get("since", 0), schedule.get("since", 0),
                    handled.get(target, 0))
        for when in _occurrences(rule, start, 8):
            if after < when <= now and when > out.get(target, (0,))[0]:
                out[target] = (when, rule)
    return out


def upcoming(schedule: dict, now: float, target: str = "system"):
    """(when, rule) of the next action for a target, or None."""
    if not schedule.get("enabled"):
        return None
    start = dt.datetime.fromtimestamp(now).date()
    found = [(when, rule) for rule in schedule.get("rules", [])
             if rule.get("enabled", True) and rule["target"] == target
             for when in _occurrences(rule, start, 8) if when > now]
    return min(found, key=lambda f: f[0], default=None)


def clash(rules: list, rule: dict) -> bool:
    """Another rule does the opposite at the same moment."""
    return any(r["id"] != rule["id"] and r["target"] == rule["target"]
               and r["time"] == rule["time"] and r["armed"] != rule["armed"]
               and set(r["days"]) & set(rule["days"]) for r in rules)
