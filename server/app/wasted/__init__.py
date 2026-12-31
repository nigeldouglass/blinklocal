"""Wasted recordings: which cameras mostly record clips with nothing in
them. counting.py does the sums and router.py serves them at /api/wasted.
Nothing is stored: the figures follow the clips and their tags."""

from .router import router

__all__ = ["router"]
