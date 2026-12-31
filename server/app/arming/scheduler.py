"""Carries out the weekly rules.

Each action happens once, at its time. A change by hand after that stands
until the next one. If Blink fails, it is tried again after 1, 2, 5 and
then every 10 minutes until schedule.RECENT_SECONDS have passed, and the
miss is written in the log. The same limit applies after the server has
been off: only the newest missed action for each target is considered.
"""

import concurrent.futures
import logging
import threading
import time

from . import schedule, service, store

log = logging.getLogger("arming.scheduler")

TICK_SECONDS = 15
RETRY_SECONDS = (60, 120, 300, 600)


class ArmingScheduler:
    def __init__(self, controller, now=time.time):
        self.controller = controller
        self._now = now
        self._stop = threading.Event()
        self._thread = None
        self._tries = {}      # (target, when) -> (times tried, next try)

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="arming-schedule")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - keep the schedule alive
                log.exception("arming schedule check failed")

    def tick(self):
        now = self._now()
        waiting = schedule.due(store.get_schedule(), now, store.handled())
        self._tries = {k: v for k, v in self._tries.items()
                       if waiting.get(k[0], (None,))[0] == k[1]}
        for target, (when, rule) in waiting.items():
            if now - when > schedule.RECENT_SECONDS:
                log.warning("scheduled %s of %s missed",
                            "arm" if rule["armed"] else "disarm", target)
                store.mark_handled(target, when,
                                   {"armed": rule["armed"], "due": when,
                                    "name": self._name(target)})
                continue
            tried, next_try = self._tries.get((target, when), (0, 0))
            if now < next_try:
                continue
            done = self._apply(target, rule["armed"])
            if done is None:        # a change by hand is still under way
                continue
            if done:
                store.mark_handled(target, when)
            else:
                wait = RETRY_SECONDS[min(tried, len(RETRY_SECONDS) - 1)]
                self._tries[(target, when)] = (tried + 1, self._now() + wait)

    def _name(self, target):
        try:
            return self.controller._find(target)[1]
        except (service.NotAvailable, service.UnknownTarget):
            return ""

    def _apply(self, target, armed):
        targets = (self.controller.system_targets() if target == "system"
                   else [target])
        if not targets:             # signed out of Blink: try again later
            return False
        jobs = []
        waiting = False
        for one in targets:
            try:
                jobs.append(self.controller.start(one, armed, "Schedule", "schedule"))
            except service.Waiting:
                waiting = True
            except service.NotAvailable:
                return False
            except service.UnknownTarget:
                log.warning("the schedule names a camera that has gone: %s", one)
                return False
        concurrent.futures.wait(jobs)
        if waiting:
            return None
        return all(job.result() for job in jobs)
