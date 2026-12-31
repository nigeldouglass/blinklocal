"""Runs backups when they are due, one at a time.

A backup that fails is tried again twice, half an hour apart. Then admins
get an alert, and another when backups work again. One missed while the
server was off is made when it is back."""

import datetime as dt
import logging
import threading

from ..ai import service as ai
from ..backup.contents import Contents
from . import mirror, store
from .places import PlaceError, Stopped

log = logging.getLogger("blinklocal.autobackup")

TICK = 30
RETRIES = 2
RETRY = dt.timedelta(minutes=30)


class Runner:
    def __init__(self, clip_store, names, alert=lambda event: None):
        self.clip_store, self.names, self.alert = clip_store, names, alert
        self.busy = threading.Lock()
        self._end, self._stop = threading.Event(), threading.Event()
        self.text, self.done, self.total = "", 0, 0

    # ---------- the schedule ----------

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="autobackup").start()

    def stop(self):
        self._end.set()
        self._stop.set()

    def _loop(self):
        while not self._end.wait(TICK):
            try:
                due = store.next_run(store.settings(), store.state())
                if due and due <= dt.datetime.now():
                    self.run(by_hand=False)
            except Exception:  # noqa: BLE001 - try again next time
                log.exception("the backup schedule failed")

    # ---------- one backup ----------

    def running(self):
        return self.busy.locked()

    def say(self, text):
        self.text = text

    def look(self):
        if self._stop.is_set():
            raise Stopped()

    def step(self, n):
        self.done += n
        self.look()

    def begin(self):
        """By hand, in the background. False when one is running."""
        if self.running():
            return False
        threading.Thread(target=self.run, daemon=True, name="autobackup-now").start()
        return True

    def cancel(self):
        if self.running():
            self._stop.set()

    def run(self, by_hand=True):
        if not self.busy.acquire(blocking=False):
            return
        place = None
        try:
            if not self._end.is_set():
                self._stop.clear()
            self.text, self.done, self.total = "Connecting", 0, 0
            s, before = store.settings(), store.state()
            tries = 0 if by_hand or not before.get("retry_at") else int(before.get("tries") or 0)
            start = dt.datetime.now()
            # Noted first, so that a backup which brings the server down
            # isn't started again as soon as it is back.
            store.note(started=start.isoformat(timespec="seconds"), retry_at=None)
            try:
                if not s["place"]:
                    raise PlaceError("Choose where backups go first.")
                place = store.connect(s["place"])
                box = Contents(self.clip_store, self.names(), s["cameras"])
                counts = mirror.copy(place, box, s["parts"], self, ai.get_record)
            except Stopped:
                store.note(result={"at": _now(), "ok": False, "problem": "The backup was stopped.",
                                   "by_hand": by_hand})
                return
            except Exception as exc:  # noqa: BLE001 - told to the person
                if not isinstance(exc, PlaceError):
                    log.exception("the backup failed")
                self._failed(str(exc) if isinstance(exc, PlaceError) else
                             "Something went wrong. The server's log says more.", by_hand, tries)
                return
            store.note(result={"at": _now(), "ok": True, "counts": counts, "bytes": self.done,
                               "by_hand": by_hand}, last_ok=_now(), tries=0, alerted=False)
            log.info("backup done: %s", counts)
            if before.get("alerted"):
                self.alert({"title": "Backups are working again",
                            "message": "The latest automatic backup finished."})
        finally:
            if place:
                place.close()
            self.busy.release()

    def _failed(self, problem, by_hand, tries):
        log.warning("backup failed: %s", problem)
        store.note(result={"at": _now(), "ok": False, "problem": problem, "by_hand": by_hand})
        if by_hand:
            return
        if tries < RETRIES:
            retry = dt.datetime.now() + RETRY
            store.note(tries=tries + 1, retry_at=retry.isoformat(timespec="seconds"))
            return
        store.note(tries=0, retry_at=None)
        if not store.state().get("alerted"):
            store.note(alerted=True)
            self.alert({"title": "The automatic backup failed", "message": problem})


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
