"""Battery voltage, temperature and signal per camera over time.

One text file, a line per reading:

    n,<camera id>,<name>
    r,<camera id>,<unix time>,<volts>,<°C>,<Wi-Fi>,<sync signal>

Empty fields were not reported. A line that can't be read is skipped, so
damage to part of the file costs only that part. About 700 KB for eight
cameras over a year.
"""

import datetime
import statistics
import threading
import time

from . import files

FILE = "history.csv"
SAMPLE_SECONDS = 30 * 60
KEEP_DAYS = 366
FULL_DAYS = 14                 # every reading is kept this long
THIN_SECONDS = 3 * 3600        # then one in each three hours
DAY = 86400
MAX_POINTS = 400               # sent to the page for each line

# "Battery is falling". The advised lithium AA cells hold about 1.5 V or
# more for most of their life (roughly two years) and then drop quickly.
# At a normal pace a cell loses about 0.02 V in four weeks, so a loss of
# 0.05 V in that time is well outside it.
FALL_DAYS = 28
FALL_MIN_DAYS = 10             # days with readings needed to judge
FALL_VOLTS = 0.05
FALL_COLDER_C = 3              # cold lowers the voltage by itself
NEW_CELLS_VOLTS = 0.10         # a jump up means fresh batteries


def _num(text):
    return float(text) if text != "" else None


def _text(value):
    return "" if value is None else f"{value:g}"


class History:
    def __init__(self):
        self._lock = threading.RLock()
        self._names = {}
        self._rows = {}            # camera id -> [(t, volts, c, wifi, sync)]
        self._writable = True
        self._load()

    # -- file ---------------------------------------------------------

    def _load(self):
        bad = 0
        try:
            with open(files.path(FILE), encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        self._read_line(line.rstrip("\n"))
                    except (ValueError, IndexError):
                        bad += 1
        except FileNotFoundError:
            return
        except OSError as exc:
            # Don't write over a file that may be fine.
            files.log.error("readings could not be read: %s", exc)
            self._writable = False
            return
        for rows in self._rows.values():
            rows.sort(key=lambda r: r[0])
        if bad:
            files.log.error("%d damaged lines in the readings were skipped", bad)
            files.keep_damaged(FILE)
            self._save()

    def _read_line(self, line):
        if not line:
            return
        parts = line.split(",")
        if parts[0] == "n":
            self._names[parts[1]] = line.split(",", 2)[2]
        elif parts[0] == "r" and len(parts) == 7:
            t = int(parts[2])
            if not 1_600_000_000 < t < time.time() + DAY:
                raise ValueError("impossible time")
            self._rows.setdefault(parts[1], []).append(
                (t, *(_num(p) for p in parts[3:])))
        else:
            raise ValueError("unknown line")

    def _save(self):
        if not self._writable:
            return
        out = [f"n,{cid},{name}" for cid, name in self._names.items()]
        for cid, rows in self._rows.items():
            out += [f"r,{cid},{r[0]}," + ",".join(_text(v) for v in r[1:])
                    for r in rows]
        files.write(FILE, "\n".join(out) + "\n")

    # -- recording ----------------------------------------------------

    def due(self, now):
        with self._lock:
            last = max((r[-1][0] for r in self._rows.values() if r), default=0)
        # A clock that was wrong and is now right must not stop recording.
        return now - last >= SAMPLE_SECONDS - 30 or last > now + 60

    def add(self, cameras, now):
        """Record one reading for each camera that is online."""
        now = int(now)
        added = 0
        with self._lock:
            for cam in cameras:
                values = (cam.get("voltage"), cam.get("temperature_c"),
                          cam.get("wifi"), cam.get("sync_signal"))
                cid = str(cam.get("id") or "").replace(",", "")
                if not cid or cam.get("online") is not True or not any(
                        v is not None for v in values):
                    continue        # an offline camera's figures are old
                self._names[cid] = " ".join(str(cam.get("name") or cid).split())
                self._rows.setdefault(cid, []).append((now, *values))
                added += 1
            if added:
                self._thin(now)
                self._save()
        return added

    def _thin(self, now):
        for cid, rows in list(self._rows.items()):
            kept, slot = [], None
            for r in rows:
                if r[0] < now - KEEP_DAYS * DAY:
                    continue
                if r[0] < now - FULL_DAYS * DAY:
                    this = r[0] // THIN_SECONDS
                    if this == slot:
                        continue
                    slot = this
                kept.append(r)
            if kept:
                self._rows[cid] = kept
            else:
                del self._rows[cid]
                self._names.pop(cid, None)

    # -- reading ------------------------------------------------------

    def series(self, days, now=None):
        """What the page plots: for each camera, points for the two lines
        and the same figures as a table by day (by month over a year)."""
        now = now or time.time()
        since = now - days * DAY
        with self._lock:
            rows = {cid: list(r) for cid, r in self._rows.items()}
            names = dict(self._names)
        out = []
        for cid, all_rows in rows.items():
            shown = [r for r in all_rows if r[0] >= since]
            out.append({
                "id": cid, "name": names.get(cid, cid),
                "started_at": all_rows[0][0],
                "temperature": _measure(shown, 2, days),
                "voltage": _measure(shown, 1, days),
            })
        out.sort(key=lambda c: c["name"].lower())
        return {"days": days,
                "started_at": min((c["started_at"] for c in out), default=None),
                "cameras": out}

    def falling(self, camera_id, now=None):
        """{from, to, days} when a battery is clearly running down, else
        None. Compares the middle voltage of the last three days with the
        first five of the past four weeks, and says nothing when there is
        too little to go on or when colder weather could explain it."""
        now = now or time.time()
        with self._lock:
            rows = [r for r in self._rows.get(str(camera_id), [])
                    if r[0] >= now - FALL_DAYS * DAY and r[1] is not None
                    and r[2] is not None]
        days = []
        for day, group in _group(rows, "%Y-%m-%d"):
            days.append((group[0][0], statistics.median(r[1] for r in group),
                         statistics.median(r[2] for r in group)))
        for i in range(len(days) - 1, 0, -1):
            if days[i][1] - days[i - 1][1] >= NEW_CELLS_VOLTS:
                days = days[i:]
                break
        if len(days) < FALL_MIN_DAYS or now - days[-1][0] > 3 * DAY:
            return None
        first, last = days[:5], days[-3:]
        start = statistics.median(d[1] for d in first)
        end = statistics.median(d[1] for d in last)
        colder = (statistics.median(d[2] for d in first)
                  - statistics.median(d[2] for d in last))
        # Every one of the last three days has to be down, not just one.
        if (start - max(d[1] for d in last) < FALL_VOLTS - 1e-9
                or colder > FALL_COLDER_C):
            return None
        return {"from": round(start, 2), "to": round(end, 2),
                "days": round((days[-1][0] - days[0][0]) / DAY)}


def _group(rows, fmt):
    """[(local date text, rows)] in order."""
    out = []
    for r in rows:
        key = datetime.datetime.fromtimestamp(r[0]).strftime(fmt)
        if not out or out[-1][0] != key:
            out.append((key, []))
        out[-1][1].append(r)
    return out


def _measure(rows, column, days):
    rows = [r for r in rows if r[column] is not None]
    table = [{"from": key,
              "low": min(r[column] for r in group),
              "high": max(r[column] for r in group)}
             for key, group in _group(rows, "%Y-%m" if days > 31 else "%Y-%m-%d")]
    points = [(r[0], r[column]) for r in rows]
    if len(points) > MAX_POINTS:
        # Keep the lowest and highest of each stretch, so the plot never
        # hides a cold night.
        width = days * DAY / (MAX_POINTS / 2)
        picked, group, slot = [], [], None
        for p in points + [None]:
            this = None if p is None else int(p[0] // width)
            if group and this != slot:
                ends = {min(group, key=lambda q: q[1]),
                        max(group, key=lambda q: q[1])}
                picked += sorted(ends)
                group = []
            if p is not None:
                group.append(p)
                slot = this
        points = picked
    return {"points": points, "table": table,
            "latest": rows[-1][column] if rows else None,
            "readings": len(rows)}
