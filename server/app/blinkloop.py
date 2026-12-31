"""One dedicated event loop for all blinkpy work.

blinkpy is asyncio-based and its aiohttp session is bound to the loop
it was created on, so every blinkpy coroutine (login, refresh,
manifest, prepare_download, download_video, camera.refresh) must run
on this one background loop. A call from any other loop fails with
aiohttp's "Timeout context manager should be used inside a task".

FastAPI handlers, the startup login and the notification poller
submit work here with run_sync() / submit() / run_async(); the clip
index and downloader were always on this loop.
"""

import asyncio
import logging
import threading

log = logging.getLogger("blinklocal.blinkloop")

_loop = None
_lock = threading.Lock()
_thread = None


def _get_loop():
    global _loop, _thread
    with _lock:
        if _loop is None or _loop.is_closed():
            _loop = asyncio.new_event_loop()
            asyncio.set_event_loop(_loop)

            def _run():
                _loop.run_forever()

            _thread = threading.Thread(target=_run, name="blinkloop",
                                       daemon=True)
            _thread.start()
        return _loop


def get_loop():
    """The background blink loop, started if needed."""
    return _get_loop()


def submit(coro):
    """Schedule coro on the blink loop; returns a concurrent.futures.Future."""
    return asyncio.run_coroutine_threadsafe(coro, _get_loop())


def run_sync(coro, timeout=None):
    """Run coro on the blink loop and block the caller until it finishes."""
    return submit(coro).result(timeout)


async def run_async(coro, timeout=None):
    """Run coro on the blink loop, awaiting the caller's loop.

    For async callers (FastAPI handlers, the poller): the coroutine
    still runs on the blink loop, but the caller waits without
    blocking its own loop.
    """
    future = asyncio.wrap_future(submit(coro))
    if timeout is None:
        return await future
    return await asyncio.wait_for(future, timeout)
