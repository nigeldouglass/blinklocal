"""Camera thumbnail endpoints.

GET  /api/cameras/thumbnails            every camera, thumb or not
GET  /api/cameras/thumbnails/{id}       the JPEG (404 when none yet)
POST /api/cameras/thumbnails/{id}       grab one now ({source} optional)
POST /api/cameras/thumbnails/run-all    every camera, per settings
GET  /api/cameras/thumbnails/settings   automatic grab settings
PUT  /api/cameras/thumbnails/settings   patch the settings
"""

import logging
import threading

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from .. import blink_client
from ..account import auth
from . import capture, scheduler, settings_store

log = logging.getLogger("blinklocal.camthumbs.router")


def _err(status, message):
    return JSONResponse({"error": message}, status_code=status)


def camera_names():
    """{camera_id: name} for every camera on the account."""
    try:
        return {str(c["camera_id"]): c.get("name", "")
                for c in blink_client.session.camera_list()}
    except Exception:  # noqa: BLE001 - thumbs are not critical
        return {}


def create_router(clip_store, live_manager=None):
    router = APIRouter(prefix="/api/cameras/thumbnails", tags=["cameras"])

    @router.get("")
    def list_thumbnails():
        names = camera_names()
        out = []
        for cid, name in sorted(names.items()):
            info = capture.meta(cid) or {}
            out.append({"camera_id": cid, "name": name,
                        "has_thumb": capture.has_thumb(cid),
                        "updated_at": info.get("updated_at"),
                        "source": info.get("source")})
        return {"cameras": out}

    @router.get("/settings")
    def get_settings():
        return settings_store.get_settings()

    @router.put("/settings", dependencies=[Depends(auth.require_admin)])
    async def put_settings(request: Request):
        try:
            patch = await request.json()
        except Exception:
            return _err(400, "request body must be JSON")
        try:
            return settings_store.update_settings(patch)
        except ValueError as exc:
            return _err(400, str(exc))

    @router.post("/run-all", dependencies=[Depends(auth.require_admin)])
    def run_all():
        def _work():
            try:
                scheduler.run_all(clip_store, live_manager, camera_names)
            except Exception:  # noqa: BLE001 - never kill the request thread
                log.exception("run-all thumbnail grab failed")

        threading.Thread(target=_work, daemon=True,
                         name="camthumbs-run-all").start()
        return {"started": True}

    @router.get("/{camera_id}")
    def get_thumbnail(camera_id: str):
        path = capture.thumb_path(camera_id)
        if not capture.has_thumb(camera_id):
            return _err(404, "no thumbnail for this camera yet")
        with open(path, "rb") as fh:
            data = fh.read()
        return Response(data, media_type="image/jpeg",
                        headers={"Cache-Control": "no-cache"})

    @router.post("/{camera_id}")
    async def capture_one(request: Request, camera_id: str):
        source = settings_store.get_settings()["source"]
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("source"):
                source = body["source"]
        except Exception:
            pass  # no body or bad JSON: use the configured source
        try:
            path = capture.capture(
                camera_id, source, clip_store, camera_names(),
                live_busy=lambda: bool(
                    live_manager and live_manager.has_session()))
        except capture.CaptureError as exc:
            return _err(422, str(exc))
        except Exception as exc:  # noqa: BLE001
            log.exception("thumbnail capture failed for %s", camera_id)
            return _err(500, "thumbnail capture failed")
        info = capture.meta(camera_id) or {}
        return {"camera_id": camera_id, "ok": True, "path": path,
                "updated_at": info.get("updated_at"), "source": source}

    return router
