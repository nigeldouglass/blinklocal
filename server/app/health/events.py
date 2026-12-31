"""Turns checks into problems that open once and close once.

A problem has to last for its waiting time before it opens, and stay
away for a while before it closes, so something that comes and goes does
not send a string of alerts. A check with no answer changes nothing.
"""

import json
import time

from . import files

FILE = "state.json"
# Longer than this between looks means the server was asleep or stopped.
# What happened meanwhile is not known, so waiting starts again.
GAP_SECONDS = 5 * 60


def _dict(value):
    return value if isinstance(value, dict) else {}


class Problems:
    def __init__(self):
        data = files.read_json(FILE)
        self.last_look = data.get("last_look") or 0
        self.last_heard = data.get("last_heard")
        self._waiting = _dict(data.get("waiting"))
        self._open = {k: v for k, v in _dict(data.get("open")).items()
                      if isinstance(v, dict) and v.get("id") and v.get("title")}
        self._saved = None

    def open(self):
        """Open problems, oldest first."""
        return sorted((dict(p, key=k) for k, p in list(self._open.items())),
                      key=lambda p: p.get("since") or 0)

    def open_keys(self):
        return set(self._open)

    def update(self, checks, now=None, tell=True, blink_listed=True):
        """Apply one round of checks. Returns the events to send.
        tell=False still follows the problems but sends nothing."""
        now = now or time.time()
        if not 0 <= now - self.last_look <= GAP_SECONDS:
            self._waiting = {k: now for k in self._waiting}
            for problem in self._open.values():
                problem["ok_since"] = None
        self.last_look = now
        events = []
        seen = {c["key"]: c for c in checks if c.get("open_after") is not None}

        for key, check in seen.items():
            problem = self._open.get(key)
            if check["bad"]:
                if problem:
                    problem["ok_since"] = None
                    continue
                since = self._waiting.setdefault(key, now)
                if now - since >= check["open_after"]:
                    started = min(check.get("since") or since, since)
                    self._open[key] = {
                        "id": f"{key}:{int(started)}", "kind": check["kind"],
                        "title": check["title"], "message": check["message"],
                        "over": check["over"], "since": started,
                        "close_after": check["close_after"],
                        "ok_since": None, "told": False}
                    del self._waiting[key]
            elif check["bad"] is None:
                self._waiting.pop(key, None)
            else:
                self._waiting.pop(key, None)
                self._fine(key, now, tell, events)

        for key in [k for k in self._open if k not in seen]:
            # Gone from the list, such as a camera taken off the account.
            # When Blink lists nothing at all, that says nothing.
            if blink_listed or self._open[key].get("kind") not in (
                    "camera", "sync", "drive"):
                self._fine(key, now, tell, events)
        for key in [k for k in self._waiting if k not in seen]:
            del self._waiting[key]

        if tell:
            for key, problem in self._open.items():
                if not problem.get("told"):
                    problem["told"] = True
                    events.append(self._event(key, problem, "open"))
        return events

    def _fine(self, key, now, tell, events):
        problem = self._open.get(key)
        if problem is None:
            return
        problem["ok_since"] = problem.get("ok_since") or now
        if now - problem["ok_since"] >= (problem.get("close_after") or 0):
            del self._open[key]
            # Nobody was told it started, so nobody needs to hear it ended.
            if tell and problem.get("told"):
                events.append(self._event(key, problem, "closed"))

    @staticmethod
    def _event(key, problem, state):
        over = problem.get("over") or "Working again"
        return {"id": problem["id"], "key": key, "state": state,
                "title": problem["title"] if state == "open" else over,
                "message": problem.get("message") or "" if state == "open"
                else "This is over: " + problem["title"] + ".",
                "since": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                       time.gmtime(problem.get("since") or 0))}

    def save(self):
        """Write when a problem changed, or every few minutes so that a
        quick restart keeps the waiting times."""
        now = {"waiting": self._waiting, "open": self._open}
        text = json.dumps(now)
        if self._saved and self._saved[0] == text \
                and 0 <= self.last_look - self._saved[1] < 180:
            return
        files.write(FILE, json.dumps(dict(now, last_look=self.last_look,
                                          last_heard=self.last_heard), indent=1))
        self._saved = (text, self.last_look)
