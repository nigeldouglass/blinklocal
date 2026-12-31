"""Compatibility shim: the blink loop moved to app/blinkloop.py.

Every blinkpy call (login, refresh, manifest, downloads) runs on the
one background loop there. This re-export keeps existing
``from . import loop`` imports in the clips package working.
"""

from ..blinkloop import get_loop, run_async, run_sync, submit  # noqa: F401
