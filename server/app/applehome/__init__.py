"""Apple Home: what the bridge program (applehome/ in the project) needs.

The bridge runs beside this server, on any always-on computer at home,
because Apple Home finds accessories by multicast and that doesn't leave
a Docker container on a Mac. It talks only to the routes in bridge.py,
with a token of its own. It never sees the Blink sign-in, a clip or the
settings, and can't do anything an admin has not turned on.

    from . import applehome

    applehome.register(app, session, clip_store, liveview_manager, arming)
    ...
    app.state.applehome.stop()            # on shutdown

  store.py      data/applehome/: the settings and the token's hash
  service.py    what the bridge is told, and what it reported
  live.py       live views opened by Apple Home
  snapshots.py  the newest saved picture of a camera
  router.py     /api/applehome, the settings page
  bridge.py     /applehome-bridge, for the bridge only
"""

import logging

from . import service as _service

log = logging.getLogger("applehome")


def register(app, session, clip_store, live_manager, controller=None):
    """controller: the arming Controller, or None without arming."""
    from ..clips import index
    from .bridge import create_router as bridge_router
    from .live import HomeLive
    from .router import create_router
    from .service import service

    service.start(session, clip_store, controller, HomeLive(live_manager))
    if service.motion not in index.motion_listeners:
        index.motion_listeners.append(service.motion)
    app.include_router(create_router(service))
    app.include_router(bridge_router(service))
    app.state.applehome = service
    return service


def clip_tagged(clip, tagged):
    """The AI has tagged a new clip. Called from the tagging thread."""
    _service.service.clip_tagged(clip, tagged)
