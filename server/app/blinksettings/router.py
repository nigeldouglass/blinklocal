"""REST endpoints for settings kept by Blink. All admin only.

  GET /api/blink-settings/night-vision/{camera_id}   asks Blink
  PUT /api/blink-settings/night-vision/{camera_id}   {"value": "auto"}
  GET /api/blink-settings/alerts                     asks Blink
  PUT /api/blink-settings/alerts                     {"flag": "motion", "on": false}
"""

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool

from .. import blinkask
from ..account import auth
from . import alertflags, nightvision

log = logging.getLogger("blink_settings")

READ_SECONDS = 45
CHANGE_SECONDS = 100


class NightVision(BaseModel):
    value: Literal["off", "on", "auto"]


class Alert(BaseModel):
    flag: str = Field(min_length=1, max_length=100)
    on: StrictBool


def create_router(get_blink) -> APIRouter:
    router = APIRouter(prefix="/api/blink-settings", tags=["blink settings"],
                       dependencies=[Depends(auth.require_admin)])
    turn = {}

    async def in_turn(coro_fn):
        """One at a time, on the Blink loop."""
        lock = turn.setdefault("lock", asyncio.Lock())
        async with lock:
            return await coro_fn()

    async def ask(coro_fn, seconds):
        try:
            return await blinkask.run(in_turn(coro_fn), seconds)
        except blinkask.BlinkError as exc:
            raise HTTPException(502, str(exc)) from exc

    def signed_in():
        blink = get_blink()
        if blink is None:
            raise HTTPException(503, "This server is not signed in to Blink.")
        return blink

    def camera(camera_id):
        blink = signed_in()
        cam = nightvision.find(blink, camera_id)
        if cam is None:
            raise HTTPException(404, "That camera is not on the Blink account.")
        return blink, cam

    @router.get("/night-vision/{camera_id}")
    async def get_night_vision(camera_id: str) -> dict:
        blink, cam = camera(camera_id)
        model = getattr(cam, "product_type", None)
        if not nightvision.can_change(cam):
            return {"can_change": False, "model": model or None, "value": None}
        value = await ask(lambda: nightvision.read(blink, cam), READ_SECONDS)
        return {"can_change": True, "model": model, "value": value}

    @router.put("/night-vision/{camera_id}")
    async def put_night_vision(camera_id: str, body: NightVision,
                               user: dict = Depends(auth.require_admin)) -> dict:
        blink, cam = camera(camera_id)
        if not nightvision.can_change(cam):
            raise HTTPException(409, "Night vision can't be changed here for this camera.")
        log.info("night vision of camera %s to %s, asked for by %s", camera_id,
                 body.value, user.get("email"))
        value = await ask(lambda: nightvision.change(blink, cam, body.value),
                          CHANGE_SECONDS)
        return {"can_change": True, "model": cam.product_type, "value": value}

    @router.get("/alerts")
    async def get_alerts() -> dict:
        blink = signed_in()
        return alertflags.view(await ask(lambda: alertflags.read(blink), READ_SECONDS))

    @router.put("/alerts")
    async def put_alert(body: Alert, user: dict = Depends(auth.require_admin)) -> dict:
        blink = signed_in()

        async def change():
            try:
                return await alertflags.change(blink, body.flag, body.on)
            except KeyError:
                return None

        log.info("Blink alert %r to %s, asked for by %s", body.flag,
                 "on" if body.on else "off", user.get("email"))
        flags = await ask(change, CHANGE_SECONDS)
        if flags is None:
            raise HTTPException(404, "Blink no longer lists that alert. Open this page again.")
        return alertflags.view(flags)

    return router
