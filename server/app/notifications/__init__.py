"""Notifications.

poller.py watches for camera events (new clips, arming, low battery) and
delivery.py decides who is told, when and how. Each person's choices are
in people.py, their ntfy phone account in phones.py, and the ways of
sending an alert in channels.py. rules.py, snooze.py and nearby.py hold
the choices per camera, paused cameras and shared alerts; unusual.py
notices animals that have stopped turning up.

Wiring:

    from app.notifications import router, start_poller, stop_poller
    app.include_router(router)                     # in main.py
    await start_poller(session)                    # in the lifespan, after login
    await stop_poller()                            # on shutdown
"""

from .api import router
from .poller import start_poller, stop_poller

__all__ = ["router", "start_poller", "stop_poller"]