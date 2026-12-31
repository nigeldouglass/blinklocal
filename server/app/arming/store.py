"""Files for arming.

  data/arming.json         the weekly rules, off until an admin turns them on
  data/arming_state.json   the last changes and who made them, and which
                           scheduled actions have been dealt with
"""

import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid

from . import schedule

log = logging.getLogger("arming.store")

LOG_KEPT = 100
RULES_MAX = 50
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_lock = threading.RLock()


def _path(name: str) -> str:
    return os.path.join(os.environ.get("DATA_DIR", "/data"), name)


def _read(name: str) -> dict:
    try:
        with open(_path(name), encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
        raise ValueError("not an object")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.error("%s can't be read (%s); starting fresh", name, exc)
        try:
            os.replace(_path(name), _path(name) + ".corrupt")
        except OSError:
            pass
        return {}


def _write(name: str, data: dict) -> None:
    path = _path(name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".arming-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, path)       # mkstemp made it 0600
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------- the rules

def _good_rule(rule) -> bool:
    try:
        return (isinstance(rule["id"], str) and bool(_TIME.match(rule["time"]))
                and isinstance(rule["armed"], bool)
                and (rule["target"] == "system" or rule["target"].startswith("camera:"))
                and bool(rule["days"]) and all(d in range(7) for d in rule["days"]))
    except (KeyError, TypeError, AttributeError):
        return False


def _number(value) -> float:
    return value if isinstance(value, (int, float)) else 0


def get_schedule() -> dict:
    with _lock:
        data = _read("arming.json")
    rules = data.get("rules")
    return {"enabled": data.get("enabled") is True,
            "since": _number(data.get("since")),
            "rules": [dict(r, enabled=r.get("enabled") is not False,
                           since=_number(r.get("since")))
                      for r in (rules if isinstance(rules, list) else [])
                      if _good_rule(r)]}


def set_enabled(on: bool) -> dict:
    with _lock:
        data = get_schedule()
        if data["enabled"] != on:
            data.update(enabled=on, since=time.time())
            _write("arming.json", data)
    return data


def save_rule(patch: dict, rule_id: str | None = None) -> dict:
    """Add a rule, or change the fields given. Raises ValueError with a
    message for people, KeyError when the rule has gone."""
    with _lock:
        data = get_schedule()
        old = next((r for r in data["rules"] if r["id"] == rule_id), None)
        if rule_id is not None and old is None:
            raise KeyError(rule_id)
        if old is None and len(data["rules"]) >= RULES_MAX:
            raise ValueError(f"There can be up to {RULES_MAX} times.")
        rule = {"enabled": True, "target": "system",
                **(old or {"id": uuid.uuid4().hex[:12]}), **patch}
        if not isinstance(rule.get("time"), str) or not _TIME.match(rule["time"]):
            raise ValueError("Choose a time.")
        if not rule.get("days"):
            raise ValueError("Choose at least one day.")
        rule["days"] = sorted(set(rule["days"]))
        if not _good_rule(rule):
            raise ValueError("That time can't be saved.")
        if rule["enabled"] and schedule.clash(
                [r for r in data["rules"] if r["enabled"]], rule):
            raise ValueError("Another time does the opposite at the same moment.")
        if rule != old:
            rule["since"] = time.time()
        data["rules"] = ([rule if r is old else r for r in data["rules"]]
                         if old else data["rules"] + [rule])
        _write("arming.json", data)
    return rule


def delete_rule(rule_id: str) -> None:
    with _lock:
        data = get_schedule()
        kept = [r for r in data["rules"] if r["id"] != rule_id]
        if len(kept) == len(data["rules"]):
            raise KeyError(rule_id)
        _write("arming.json", dict(data, rules=kept))


# ------------------------------------------------------------- the log

def _state() -> dict:
    data = _read("arming_state.json")
    for key, kind in (("handled", dict), ("log", list)):
        if not isinstance(data.get(key), kind):
            data[key] = kind()
    data["handled"] = {k: _number(v) for k, v in data["handled"].items()}
    data["log"] = [e for e in data["log"] if isinstance(e, dict) and e.get("target")]
    return data


def _add(data: dict, **entry) -> None:
    data["log"] = ([{"at": time.time(), **entry}] + data["log"])[:LOG_KEPT]


def handled() -> dict:
    with _lock:
        return _state()["handled"]


def mark_handled(target: str, when: float, missed: dict | None = None) -> None:
    """This scheduled action, and any before it, needs nothing more."""
    with _lock:
        data = _state()
        data["handled"][target] = max(when, data["handled"].get(target, 0))
        if missed:
            _add(data, target=target, source="schedule", who="Schedule",
                 result="missed", **missed)
        _write("arming_state.json", data)


def record(target, name, armed, who, source, result, error, manual_at) -> None:
    """Log a change. manual_at: when a person made it, which also settles
    every scheduled action due before then."""
    with _lock:
        data = _state()
        _add(data, target=target, name=name, armed=armed, who=who,
             source=source, result=result, error=error)
        if manual_at:
            key = "system" if target.startswith("system:") else target
            data["handled"][key] = max(manual_at, data["handled"].get(key, 0))
        _write("arming_state.json", data)


def recent(limit: int = 20) -> list[dict]:
    with _lock:
        return _state()["log"][:limit]


def last_changes() -> dict:
    """target -> the last change that worked."""
    out = {}
    for entry in recent(LOG_KEPT):
        if entry.get("result") == "done":
            out.setdefault(entry["target"], {k: entry.get(k) for k in
                                             ("at", "who", "source", "armed")})
    return out
