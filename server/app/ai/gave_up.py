"""Clips the AI could not tag, so that they are never taken for clips it
found nothing in. An entry stops counting once the clip has been tagged.

data/ai/gave_up.json: {clip id: {"at": time, "why": reason}}.
"""

import json
import logging
import os
import threading
import time

from . import store

log = logging.getLogger("blinklocal.ai")

KEEP = 2000
_lock = threading.Lock()


def _file():
    return os.path.join(store.AI_DIR, "gave_up.json")


def load():
    try:
        with open(_file(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def note(clip_id, why):
    """Never raises: this is only a note for the reports."""
    try:
        with _lock:
            data = load()
            data.pop(str(clip_id), None)        # so the newest are last
            data[str(clip_id)] = {
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "why": str(why)[:200]}
            store.ensure_dirs()
            tmp = _file() + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(dict(list(data.items())[-KEEP:]), f, indent=1)
            os.replace(tmp, _file())
    except Exception as exc:  # noqa: BLE001
        log.warning("could not note that clip %s was not tagged: %s", clip_id, exc)
