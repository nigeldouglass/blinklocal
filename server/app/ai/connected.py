"""Whether there is an AI to ask, and it answers now.

service.is_set_up() only says that one was chosen. This also knocks on
the door of a server at home, and keeps the answer for a minute. An
online service is never contacted just to find out: one that is set up
counts as connected.

Both functions can wait a few seconds for the server, so call them from a
thread, never from the event loop.
"""

import threading
import time

from . import service, store

KEEP_SECONDS = 60

_lock = threading.Lock()
_last = {"address": None, "answers": False, "at": None}


def connected():
    settings = store.load_settings()
    if not service.is_set_up(settings):
        return False
    if service.effective_mode(settings) == "mock":      # AI_MOCK=1
        return True
    from ..health import probes
    ai = probes.ai_settings()
    if ai["use"] != "home":
        return ai["use"] == "online"
    with _lock:
        now = time.monotonic()
        if (_last["address"] != ai["address"] or _last["at"] is None
                or now - _last["at"] >= KEEP_SECONDS):
            # None: it took the call but was too busy to answer.
            answers = probes.ai_answers(ai["address"]) is not False
            _last.update(address=ai["address"], answers=answers,
                         at=time.monotonic())
        return _last["answers"]


def can_match():
    """Whether it can also be asked a question in words (matching.py). A
    server with the app's own simple protocol only tags clips."""
    return service.effective_mode() in ("auto", "openai") and connected()


def forget():
    """Ask again next time, for tests."""
    with _lock:
        _last.update(address=None, answers=False, at=None)
