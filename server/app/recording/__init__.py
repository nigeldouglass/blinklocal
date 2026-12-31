"""Recording and cache: automatic clip caching, watch windows and
local cache caps.

Wiring: call register_recording(app) from main.py's lifespan, after
register_clips(app) (see recording.py in this folder).
"""

from .recording import register_recording

__all__ = ["register_recording"]