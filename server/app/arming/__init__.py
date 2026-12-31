"""Arm and disarm Blink, by hand or on a weekly schedule.

Blink has two switches, and a camera records movement only when both are
on:

- the system: sync.async_arm(), one per Blink network;
- motion detection for one camera: camera.async_arm().

One integration point from main.py, inside the lifespan:

    from .arming import register as register_arming

    register_arming(app, session)        # returns the scheduler
    ...
    app.state.arming.stop()              # on shutdown

  blink.py      the calls to blinkpy, and reading the state back
  service.py    one change at a time, what is waiting and what failed
  schedule.py   which weekly rule is due (pure functions)
  scheduler.py  carries out the rules
  store.py      data/arming.json (rules), data/arming_state.json (log)
"""

import logging

from .router import create_router
from .scheduler import ArmingScheduler
from .service import Controller

log = logging.getLogger("arming")


def register(app, session):
    controller = Controller(lambda: session.blink if session.state == "logged_in"
                            else None)
    app.include_router(create_router(controller))
    scheduler = ArmingScheduler(controller)
    scheduler.start()
    app.state.arming = scheduler
    log.info("arming registered, schedule started")
    return scheduler
