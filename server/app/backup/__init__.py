"""A backup to download: choose what goes in, get one zip.

contents.py decides which files belong to which choice and router.py
serves it at /api/backup. The zip is laid out like the data folder and is
never written to disk."""

from .router import router

__all__ = ["router"]
