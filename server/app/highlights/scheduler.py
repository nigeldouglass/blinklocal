"""Once a day, when an admin has turned it on: yesterday's video and last
night's. Also deletes old videos, whether or not that is on."""

import datetime
import logging
import threading

from . import build, picking, shelf as shelf_mod

log = logging.getLogger("blinklocal.highlights")

TICK = 30
TIDY_TICKS = 120        # an hour


def due(settings, now):
    """True at the chosen time, or later that day if the server was off."""
    return (settings["auto"] and now.strftime("%H:%M") >= settings["time"]
            and settings["last_run"] != now.date().isoformat())


class Scheduler:
    def __init__(self, maker):
        self.maker = maker
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, daemon=True,
                         name="highlights-scheduler").start()

    def stop(self):
        self._stop.set()
        self.maker.stop()

    def _loop(self):
        ticks = 0
        while not self._stop.wait(TICK):
            try:
                if ticks % TIDY_TICKS == 0:
                    self.maker.shelf.tidy()
                ticks += 1
                now = datetime.datetime.now()
                if due(self.maker.shelf.settings(), now):
                    self.run(now)
            except Exception:       # noqa: BLE001 - try again next time
                log.exception("highlights schedule failed")

    def run(self, now):
        shelf = self.maker.shelf
        # Noted first: a build that brings the server down must not be
        # started again as soon as it is back.
        shelf.save_settings({"last_run": now.date().isoformat()})
        yesterday = now.date() - datetime.timedelta(days=1)
        for kind in picking.KINDS:
            old = shelf.get(shelf_mod.make_id(kind, yesterday))
            if old and not old.get("early"):
                continue
            while not self._stop.is_set():
                try:
                    job = self.maker.start(kind, yesterday)
                    break
                except build.Busy:          # someone is making one by hand
                    self._stop.wait(5)
            while not self._stop.is_set() and job.running():
                self._stop.wait(2)
            if self._stop.is_set():
                return
            log.info("daily highlights, %s of %s: %s", kind, yesterday,
                     job.error or job.state)
