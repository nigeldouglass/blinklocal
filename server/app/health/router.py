"""The system health endpoints. Not under /api/health, which answers
without sign-in for the container's own check."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, StrictBool

from ..account import auth
from . import monitor


class HealthSettings(BaseModel):
    alerts: StrictBool


def _watch(request):
    watch = getattr(request.app.state, "health", None)
    if watch is None:
        raise HTTPException(503, "System health is not running yet.")
    return watch


def is_admin(request: Request) -> bool:
    return (auth.current_user(request) or {}).get("role") == "admin"


def create_router():
    router = APIRouter(prefix="/api/system-health", tags=["health"])

    # Plain functions, so reading the disk runs off the main loop.
    @router.get("")
    def report(request: Request, admin: bool = Depends(is_admin)):
        return _watch(request).report(admin)

    @router.get("/problems")
    def problems(request: Request, admin: bool = Depends(is_admin)):
        return {"problems": _watch(request).open_problems(admin)}

    @router.get("/history")
    def past(request: Request, days: int = Query(default=7, ge=1, le=366)):
        return _watch(request).history.series(days)

    @router.put("/settings", dependencies=[Depends(auth.require_admin)])
    def put_settings(body: HealthSettings):
        return monitor.update_settings(body.model_dump())

    return router
