"""REST endpoints for recording and cache, mounted under /api/recording.

  GET    /api/recording/settings        current recording settings
  PUT    /api/recording/settings        merge a patch, validated
  GET    /api/recording/watchlist       per camera: counts, windows,
                                        whether it is watched now
  GET    /api/recording/cache           usage vs caps, last cleanup,
                                        USB drive space
  POST   /api/recording/cache/cleanup   cleanup now {"dry_run": bool}
  POST   /api/recording/run             one scheduler pass now, as the
                                        manual trigger {"refresh": bool}

The FastAPI import is deferred to create_router() so the rest of this
package (settings, schedules, cleanup) is testable where FastAPI is
not installed, matching the clips router.
"""

from pydantic import BaseModel

from ..account import auth
from . import service


class CleanupBody(BaseModel):
    dry_run: bool = False


class RunBody(BaseModel):
    refresh: bool = True


def create_router(settings_store=None, state=None, get_scheduler=None):
    """Build the router. The three optional dependencies exist for
    tests; the app passes none of them and everything comes from
    app.state instead."""

    from fastapi import APIRouter, Depends, HTTPException, Request

    from .state import RecordingState

    router = APIRouter(prefix="/api/recording", tags=["recording"])
    admin = [Depends(auth.require_admin)]

    def _deps(request: Request):
        clip_store = getattr(request.app.state, "clip_store", None)
        if clip_store is None:
            raise service.RecordingError(503, "clip library not ready")
        if state is not None:
            state_obj = state
        else:
            rec = getattr(request.app.state, "recording", None)
            state_obj = getattr(rec, "state", None) or RecordingState()
        if get_scheduler is not None:
            scheduler = get_scheduler()
        else:
            rec = getattr(request.app.state, "recording", None)
            scheduler = getattr(rec, "scheduler", None)
        return clip_store, state_obj, scheduler

    def _guarded(fn):
        """Run an endpoint, mapping RecordingError to an HTTP error.
        functools.wraps keeps the signature FastAPI inspects."""
        import functools

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except service.RecordingError as exc:
                raise HTTPException(status_code=exc.status,
                                    detail=exc.message) from exc
        return wrapper

    @router.get("/settings")
    @_guarded
    def get_settings_endpoint():
        return service.get_settings(settings_store)

    @router.put("/settings", dependencies=admin)
    @_guarded
    def put_settings(body: dict):
        return service.update_settings(body, settings_store)

    @router.get("/watchlist")
    @_guarded
    def watchlist_endpoint(request: Request):
        clip_store, _state, _scheduler = _deps(request)
        return service.watchlist(clip_store, settings_store)

    @router.get("/cache")
    @_guarded
    def cache_endpoint(request: Request):
        clip_store, state_obj, _scheduler = _deps(request)
        return service.cache_info(clip_store, settings_store,
                                  state=state_obj)

    @router.post("/cache/cleanup", dependencies=admin)
    @_guarded
    def cleanup_endpoint(request: Request, body: CleanupBody):
        clip_store, state_obj, _scheduler = _deps(request)
        return service.run_cleanup(clip_store, dry_run=body.dry_run,
                                   settings_store_obj=settings_store,
                                   state=state_obj)

    @router.post("/run", dependencies=admin)
    @_guarded
    def run_endpoint(request: Request, body: RunBody):
        clip_store, _state, scheduler = _deps(request)
        return service.run_once(clip_store, settings_store,
                                scheduler=scheduler,
                                force_refresh=body.refresh)

    return router