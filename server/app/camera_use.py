"""One camera is woken at a time.

Held while this server takes a picture from a camera through a short live
view. Blink runs one live view at a time and the sync module soon says
"System is busy", so other scheduled work looks here before it starts.
A person opening a live view never waits for it: the picture gives way.
"""

import threading

lock = threading.Lock()


def in_use():
    return lock.locked()
