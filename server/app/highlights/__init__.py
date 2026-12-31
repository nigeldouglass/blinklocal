"""Daily highlights: a short video of the day's best clips, and one of
the night's wildlife.

    from .highlights import register as register_highlights
    register_highlights(app, clip_store)

mounts /api/highlights and starts the thread that makes the daily videos
(when an admin has turned that on) and deletes old ones.
"""

from . import build, router, scheduler, shelf


def register(app, clip_store):
    """Call after live view is registered, or before: both are looked up
    when they are needed."""

    def busy():
        """What a build must give way to, in words, or None."""
        live = getattr(app.state, "liveview", None)
        if live is not None:
            state = live.status()
            if live.has_session() or state.get("recording"):
                return "a live view is open"
        worker = getattr(app.state, "clip_worker", None)
        if worker is not None and worker.in_flight:
            return "clips are being copied from the USB drive"
        return None

    build.purge()
    maker = build.Maker(clip_store, shelf.Shelf(), busy)
    app.state.highlights = maker
    app.include_router(router.create_router(maker))
    maker.scheduler = scheduler.Scheduler(maker)
    maker.scheduler.start()
    return maker
