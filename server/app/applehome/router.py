"""REST endpoints for the Apple Home settings page. Admins only.

  GET    /api/applehome                 settings, cameras, how the bridge is
  PUT    /api/applehome                 enabled, cameras, arming, reencode
  POST   /api/applehome/sensors         add one: {"subject", "camera_id"}
  DELETE /api/applehome/sensors/{id}
  POST   /api/applehome/token           a new token, shown this once
  DELETE /api/applehome/token           cancel it
  POST   /api/applehome/pairing         the pairing code, on request
"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool

from ..account import auth
from ..notifications import people, subjects
from . import store


class Settings(BaseModel):
    enabled: StrictBool | None = None
    arming: StrictBool | None = None
    reencode: StrictBool | None = None
    cameras: dict[str, StrictBool] | None = Field(default=None, max_length=200)


class Sensor(BaseModel):
    subject: str = Field(max_length=40)
    camera_id: str | None = Field(default=None, max_length=80)


def _words() -> list[str]:
    try:
        from ..ai import store as ai_store
        words = ai_store.load_settings().get("tag_vocabulary") or []
    except Exception:  # noqa: BLE001 - only used for suggestions
        words = []
    return subjects.suggestions(words)


def create_router(service) -> APIRouter:
    router = APIRouter(prefix="/api/applehome", tags=["applehome"],
                       dependencies=[Depends(auth.require_admin)])

    def view() -> dict:
        now = service.cameras_now()
        settings = store.see_cameras(now) if now else store.get_settings()
        listed = {str(c["camera_id"]) for c in now}
        names = {k: v["name"] for k, v in settings["cameras"].items()}
        return {
            **{k: settings[k] for k in ("enabled", "arming", "reencode")},
            "cameras": [{"id": k, **v, "gone": bool(listed) and k not in listed}
                        for k, v in settings["cameras"].items()],
            "sensors": [{**s, "name": service.sensor_name(s, names)}
                        for s in settings["sensors"]],
            "subjects": [{"id": k, "label": v} for k, v in subjects.LABELS.items()]
            + [{"id": w, "label": w.capitalize()} for w in _words()],
            "token_made_at": store.token_made_at(),
            "bridge": service.bridge(),
            # Without this, movement is found by the 5-minute refresh.
            "quick_checks": bool(people.anyone_wants_alerts()),
        }

    def saved(change) -> dict:
        try:
            change()
        except store.SettingsError as exc:
            raise HTTPException(400, str(exc)) from exc
        return view()

    @router.get("")
    def get() -> dict:
        return view()

    @router.put("")
    def put(body: Settings) -> dict:
        patch = body.model_dump(exclude_none=True)
        if not patch:
            raise HTTPException(400, "Nothing to update.")
        out = saved(lambda: store.update(patch))
        if patch.get("enabled") is False:
            service.live.end_all("Apple Home was turned off")
        return out

    @router.post("/sensors")
    def add_sensor(body: Sensor) -> dict:
        return saved(lambda: store.add_sensor(body.subject, body.camera_id))

    @router.delete("/sensors/{sensor_id}")
    def remove_sensor(sensor_id: str) -> dict:
        return saved(lambda: store.remove_sensor(sensor_id))

    @router.post("/token")
    def new_token():
        token = store.make_token()
        service.forget_bridge()
        return JSONResponse({"token": token}, headers={"Cache-Control": "no-store"})

    @router.delete("/token")
    def cancel_token() -> dict:
        store.cancel_token()
        service.forget_bridge()
        return view()

    @router.post("/pairing")
    def pairing():
        bridge = service.bridge()
        if not bridge["connected"]:
            raise HTTPException(409, "The bridge isn't connected, so its code can't be shown.")
        if bridge.get("paired"):
            raise HTTPException(409, "The bridge is already in a home. To move it, remove "
                                     "it from that home in Apple Home first.")
        setup = service.setup()
        if setup is None:
            raise HTTPException(409, "The bridge has not started its Apple Home side yet. "
                                     "Turn on Apple Home and wait a few seconds.")
        return JSONResponse(setup, headers={"Cache-Control": "no-store"})

    return router
