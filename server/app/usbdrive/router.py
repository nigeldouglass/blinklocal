"""REST endpoints for the USB drive. All admin only.

  GET  /api/usb-drive                 the drives, and what is waiting
  POST /api/usb-drive/{id}/eject      answers 202 at once
  POST /api/usb-drive/{id}/mount      answers 202 at once
"""

from fastapi import APIRouter, Depends, HTTPException

from ..account import auth
from . import service


def create_router(controller) -> APIRouter:
    router = APIRouter(prefix="/api/usb-drive", tags=["usb drive"],
                       dependencies=[Depends(auth.require_admin)])

    @router.get("")
    def state() -> dict:
        return controller.snapshot()

    def change(sync_id, action, user):
        try:
            controller.start(sync_id, action,
                             user.get("name") or user.get("email") or "An admin")
        except service.NotAvailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except service.NotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except service.NotNow as exc:
            raise HTTPException(409, str(exc)) from exc
        return state()

    @router.post("/{sync_id}/eject", status_code=202)
    def eject(sync_id: str, user: dict = Depends(auth.require_admin)) -> dict:
        return change(sync_id, "eject", user)

    @router.post("/{sync_id}/mount", status_code=202)
    def mount(sync_id: str, user: dict = Depends(auth.require_admin)) -> dict:
        return change(sync_id, "mount", user)

    return router
