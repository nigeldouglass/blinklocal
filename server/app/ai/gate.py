"""A bounded queue in front of the AI server.

The local oMLX server handles a couple of image requests at a time and
falls over with more. So no more than `tag_concurrency` tagging requests
may be in flight at once, from anywhere in the app: the batch backfill,
the Tag with AI button on a clip's page, and anything else that calls
service.tag_clip or service.tag_clip_async through the gate.

The gate is a counting semaphore of the configured size. A caller that
wants to tag asks for a slot first and holds it for the whole call:

    with gate.gated():
        service.tag_clip(clip, thumbnail_path, force_mock=True)

Requests over the limit wait their turn; nothing is dropped and no
request is ever sent while the limit is already reached.

The limit comes from the AI settings (data/ai/settings.json,
"tag_concurrency"), with AI_TAG_CONCURRENCY in the environment on top.
It is read every time a slot is taken, so changing the setting in the
Settings screen applies to the next clip without a restart. If the
limit goes up while the gate is in use the gate is rebuilt at the new
size; a lowering takes effect once the calls holding the old slots have
finished, which is harmless.
"""

import contextlib
import os
import threading

from . import store

_lock = threading.Lock()
_semaphore = None
_size = 0
_in_use = 0


def configured_limit():
    """The limit to use now: the stored setting, then the env var."""
    try:
        limit = int(store.load_settings().get(
            "tag_concurrency", store.TAG_CONCURRENCY_DEFAULT))
    except Exception:                       # a broken settings file
        limit = store.TAG_CONCURRENCY_DEFAULT
    env = os.environ.get("AI_TAG_CONCURRENCY", "")
    if env.strip():
        try:
            limit = int(env.strip())
        except ValueError:
            pass
    return max(1, min(limit, store.TAG_CONCURRENCY_MAX))


def _slot():
    """The current semaphore, rebuilt if the configured size changed."""
    global _semaphore, _size
    limit = configured_limit()
    with _lock:
        if _semaphore is None or _size != limit:
            _semaphore = threading.Semaphore(limit)
            _size = limit
        return _semaphore


@contextlib.contextmanager
def gated():
    """Hold one tagging slot for the block. Blocks while the limit is
    reached. Always released, including when the block raises."""
    sem = _slot()
    global _in_use
    sem.acquire()
    with _lock:
        _in_use += 1
    try:
        yield
    finally:
        with _lock:
            _in_use -= 1
        sem.release()


def status():
    """{limit, in_use} for the settings screen and the report. The limit
    is the configured one, whether or not a tag has been sent yet."""
    limit = configured_limit()
    with _lock:
        return {"limit": limit, "in_use": _in_use}


def reset():
    """Drop the semaphore, for tests and a settings reload."""
    global _semaphore, _size, _in_use
    with _lock:
        _semaphore = None
        _size = 0
        _in_use = 0