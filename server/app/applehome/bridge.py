"""The bridge's own routes. Its token opens these and nothing else.

  GET  /applehome-bridge/check                is the token right?
  POST /applehome-bridge/sync                 report, and get what is new
  POST /applehome-bridge/bye                  it is stopping
  GET  /applehome-bridge/snapshot/{camera}    the newest saved picture
  POST /applehome-bridge/live                 open a live view
  POST /applehome-bridge/live/{view}/keep     still watching
  GET  /applehome-bridge/live/{view}/stream   the picture and sound, MPEG-TS
  DELETE /applehome-bridge/live/{view}        finished
  PUT  /applehome-bridge/systems/{id}         arm or disarm, if allowed

Outside /api because the sign-in check there is for people. Each route
here checks the token instead, and answers only for cameras an admin has
chosen to show.
"""

import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, StrictBool

from ..arming import service as arming
from ..liveview.manager import LiveViewError
from . import store
from .service import OtherBridge

PREFIX = "/applehome-bridge"
# Short, so that an open request doesn't hold up a restart of the server.
WAIT_SECONDS = 4
LOOK_SECONDS = 0.5
_ID = r"^[A-Za-z0-9_-]{1,80}$"


class Setup(BaseModel):
    code: str = Field(pattern=r"^\d{3}-\d{2}-\d{3}$")
    uri: str = Field(pattern=r"^X-HM://[0-9A-Z]{9,20}$")


class Report(BaseModel):
    version: str = Field(default="", max_length=40)
    host: str = Field(default="", max_length=80)
    system: str = Field(default="", max_length=80)
    published: StrictBool = False
    paired: StrictBool = False
    sound: str = Field(default="", max_length=20)
    problem: str | None = Field(default=None, max_length=200)
    setup: Setup | None = None


class Sync(BaseModel):
    instance: str = Field(pattern=_ID)
    place: str = Field(pattern=_ID)
    cursor: str | None = Field(default=None, max_length=60)
    digest: str | None = Field(default=None, max_length=60)
    report: Report


class Bye(BaseModel):
    instance: str = Field(pattern=_ID)


class Open(BaseModel):
    view: str = Field(pattern=_ID)
    camera_id: str = Field(max_length=80)


class Arm(BaseModel):
    armed: StrictBool


def _token(request: Request) -> str:
    kind, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if kind.lower() == "bearer" else ""


def check_token(request: Request) -> None:
    if not store.token_ok(_token(request)):
        raise HTTPException(401, "This token is not in use. Make a new one in "
                                 "Settings, Apple Home, and run the set-up again.")


def create_router(service) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["applehome-bridge"],
                       dependencies=[Depends(check_token)], include_in_schema=False)

    @router.get("/check")
    def check() -> dict:
        """For the bridge's set-up: the address and token are right."""
        return {"ok": True, "enabled": store.get_settings()["enabled"]}

    @router.post("/sync")
    async def sync(body: Sync, request: Request) -> dict:
        try:
            service.reported(body.instance, body.place,
                             body.report.model_dump(exclude_none=True))
        except OtherBridge as exc:
            raise HTTPException(409, f"Another copy of the bridge is running on {exc}.") from exc
        until = time.monotonic() + WAIT_SECONDS
        looked = 0.0
        state = digest = None
        while True:
            if time.monotonic() - looked >= 2:
                state = await asyncio.to_thread(service.state)
                digest = service.digest(state)
                looked = time.monotonic()
            events, cursor = service.events_after(body.cursor)
            if (events or digest != body.digest or body.cursor is None
                    or time.monotonic() >= until):
                break
            await asyncio.sleep(LOOK_SECONDS)
        if not store.token_ok(_token(request)):     # cancelled meanwhile
            check_token(request)
        return {"cursor": cursor, "digest": digest, "events": events,
                "state": state if digest != body.digest else None,
                "now": time.time()}

    @router.post("/bye")
    def bye(body: Bye) -> dict:
        service.bye(body.instance)
        return {"ok": True}

    @router.get("/snapshot/{camera_id}")
    def snapshot(camera_id: str, w: int = 1280, h: int = 720):
        if service.camera_shown(camera_id) is None:
            raise HTTPException(404, "That camera is not shown in Apple Home.")
        data = service.picture(camera_id, max(64, min(w, 1920)), max(64, min(h, 1920)))
        if data is None:
            raise HTTPException(404, "There is no picture of this camera yet.")
        return Response(data, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})

    @router.post("/live")
    def live_open(body: Open) -> dict:
        if service.camera_shown(body.camera_id) is None:
            raise HTTPException(404, "That camera is not shown in Apple Home.")
        try:
            return service.live.open(body.view, body.camera_id)
        except LiveViewError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/live/{view}/keep")
    def live_keep(view: str) -> dict:
        return service.live.keep(view)

    @router.get("/live/{view}/stream")
    async def live_stream(view: str, request: Request):
        return StreamingResponse(
            service.live.stream(view, request.is_disconnected),
            media_type="video/mp2t",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @router.delete("/live/{view}")
    def live_end(view: str) -> dict:
        service.live.end(view, "closed in Home")
        return {"ok": True}

    @router.put("/systems/{network_id}", status_code=202)
    def arm(network_id: str, body: Arm) -> dict:
        try:
            service.arm(network_id, body.armed)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except arming.NotAvailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except arming.UnknownTarget as exc:
            raise HTTPException(404, str(exc)) from exc
        except arming.Waiting as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    return router
