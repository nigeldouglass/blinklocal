"""Settings kept by Blink itself: a camera's night vision, and which
alerts the Blink app sends. Admin only.

    from .blinksettings import register as register_blinksettings

    register_blinksettings(app, session)     # in main.py's lifespan

Blink is asked only when an admin opens one of these. After a change
the setting is read back, and only what Blink then says is believed.
"""

from .router import create_router


def register(app, session):
    app.include_router(create_router(
        lambda: session.blink if session.state == "logged_in" else None))
