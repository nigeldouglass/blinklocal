"""System health: is everything working, and an alert when it stops.

    from .health import register_health, register_listener

    register_health(app, clip_store)      # in main.py's lifespan
    register_listener(fn)                 # fn(event: dict)

A background thread looks once a minute at what the app already holds
in memory. It never asks Blink for anything itself.

Listeners get {id, key, state, title, message, since} when a problem
has lasted long enough to matter ("open") and again when it is over
("closed", same id). A later problem of the same kind gets a new id.
key names the problem ("camera:100002") and is the same every time.
Listeners are plain functions, called one at a time on the health
thread. The events are meant for admins only.
"""

from . import monitor as _monitor
from .router import create_router

register_listener = _monitor.register_listener


def register_health(app, clip_store):
    """Mount the endpoints and start watching. Returns the monitor."""
    watch = _monitor.HealthMonitor(app, clip_store)
    app.state.health = watch
    app.include_router(create_router())
    watch.start()
    return watch
