"""REST endpoints for Home Assistant.

  GET  /api/homeassistant            the settings, never the token
  PUT  /api/homeassistant            admin: url, token, app_url, publish
  POST /api/homeassistant/test       admin: does it answer?
  GET  /api/homeassistant/devices    where alerts can go, and my choice
  PUT  /api/homeassistant/devices    my choice
  POST /api/homeassistant/devices/test   send me a test alert
  GET  /alert-picture.jpg?key=...    one picture, no sign-in (pictures.py)
"""

import os

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StrictBool

from ..account import auth
from ..ai.store import SettingsError
from . import client, pictures, store
from .alerts import available, send_alert
from .publisher import publisher


class Settings(BaseModel):
    url: str | None = Field(default=None, max_length=300)
    token: str | None = Field(default=None, max_length=2000)
    app_url: str | None = Field(default=None, max_length=300)
    publish: StrictBool | None = None


class Devices(BaseModel):
    services: list[str] = Field(max_length=30)


def _me(request: Request) -> dict:
    user = auth.current_user(request)
    if user is None:
        raise HTTPException(401, "Sign in to choose where your alerts go.")
    return user


def create_router() -> APIRouter:
    router = APIRouter(tags=["homeassistant"])

    def view() -> dict:
        s = store.get_settings()
        return {"url": s["url"], "app_url": s["app_url"], "publish": s["publish"],
                "token_saved": bool(store.token()), "available": available(),
                "publishing": publisher.status()}

    @router.get("/api/homeassistant")
    def get_settings() -> dict:
        return view()

    @router.put("/api/homeassistant", dependencies=[Depends(auth.require_admin)])
    def put_settings(body: Settings) -> dict:
        patch = body.model_dump(exclude_none=True)
        if not patch:
            raise HTTPException(400, "Nothing to update.")
        try:
            store.update(patch)
        except SettingsError as exc:
            raise HTTPException(400, str(exc)) from exc
        publisher.nudge()
        return view()

    @router.post("/api/homeassistant/test", dependencies=[Depends(auth.require_admin)])
    def test() -> dict:
        try:
            answer = client.check()
        except client.HomeAssistantError as exc:
            raise HTTPException(502, str(exc)) from exc
        publisher.nudge()       # it answers, so don't sit out a long wait
        return answer

    @router.get("/api/homeassistant/devices")
    def devices(user: dict = Depends(_me)) -> dict:
        mine = store.services_for(user["id"])
        if not available():
            return {"available": False, "devices": [], "mine": mine}
        try:
            found = client.notify_services()
        except client.HomeAssistantError as exc:
            raise HTTPException(502, str(exc)) from exc
        return {"available": True, "devices": found, "mine": mine}

    @router.put("/api/homeassistant/devices")
    def put_devices(body: Devices, user: dict = Depends(_me)) -> dict:
        """Only services Home Assistant lists now, or ones already picked."""
        wanted = list(dict.fromkeys(body.services))
        new = set(wanted) - set(store.services_for(user["id"]))
        if new:         # dropping one works while Home Assistant is off
            try:
                new -= {s["id"] for s in client.notify_services()}
            except client.HomeAssistantError as exc:
                raise HTTPException(502, str(exc)) from exc
        if new:
            raise HTTPException(400, "Home Assistant does not list that device.")
        return {"mine": store.set_services(user["id"], wanted)}

    @router.post("/api/homeassistant/devices/test")
    async def test_devices(user: dict = Depends(_me)) -> dict:
        try:
            await send_alert({"kind": "test", "title": "BlinkLocal test alert",
                              "message": "Alerts from Blink reach this device."}, user)
        except client.HomeAssistantError as exc:
            raise HTTPException(502, str(exc)) from exc
        return {"sent": True}

    @router.get(pictures.PATH, include_in_schema=False)
    def picture(key: str = ""):
        path = pictures.open_link(key)
        if path is None:
            raise HTTPException(404, "This link has expired.")
        kind = pictures.TYPES[os.path.splitext(path)[1].lower()]
        return FileResponse(path, media_type=kind,
                            headers={"Cache-Control": "private, no-store"})

    return router
