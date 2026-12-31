"""Clip library: index, download queue and thumbnails for USB clips.

Wiring: call register_clips(app) from main.py's lifespan (see clips.py
in this folder for the exact steps).
"""

from .clips import register_clips
from .store import ClipStore

__all__ = ["register_clips", "ClipStore"]