"""Home Assistant: alerts, camera sensors and an event for each clip.

Off until an admin saves an address on the home network and an access
token. Then:

- await send_alert(alert, user) sends one alert to the phones and other
  devices that person picked, and raises when nothing was sent;
- publisher.py keeps each camera's sensors up to date and fires a
  blink_clip event when the AI has tagged a new clip.

Everything goes out on worker threads, so a slow or missing Home
Assistant never holds up the rest of the app.

Integration in main.py, inside the lifespan:

    from .homeassistant import register as register_homeassistant

    register_homeassistant(app, session, clip_store)
    ...
    app.state.homeassistant.stop()       # on shutdown
"""

import logging

from .alerts import available, has_device, replaces, send_alert
from .client import HomeAssistantError

log = logging.getLogger("homeassistant")

__all__ = ["available", "has_device", "replaces", "send_alert", "register", "HomeAssistantError"]


def register(app, session, clip_store):
    from .publisher import publisher
    from .router import create_router
    app.include_router(create_router())
    publisher.start(session, clip_store)
    app.state.homeassistant = publisher
    return publisher
