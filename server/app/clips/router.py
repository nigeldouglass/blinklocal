"""REST endpoints for the clip library, mounted under /api/clips.

The library list feeds the clip rows
(camera, time, duration, size, CACHED badge, thumbnail), the detail
feeds the player page, and the queue feeds the download status. The
FastAPI import is deferred to create_router() so this module (and the
service functions behind it) can be unit-tested where FastAPI is not
installed.

Route order matters: /queue, /refresh and /sync are registered before
/{clip_id} so they are not swallowed as an id.
"""

from fastapi.responses import FileResponse, JSONResponse

import logging
import os
import re

from ..account import auth
from . import keep, services, settings_store, sharejob, transcode

log = logging.getLogger("blinklocal.clips")


def _error(exc):
    return JSONResponse({"error": exc.message}, status_code=exc.status)


def create_router():
    """Build the APIRouter. Requires FastAPI."""
    from fastapi import APIRouter, Depends, Request

    def store_of(request: Request):
        store = getattr(request.app.state, "clip_store", None)
        if store is None:
            raise services.ClipServiceError(503, "clip store not initialised")
        return store

    def blink_of(request: Request):
        return getattr(request.app.state, "blink", None)

    router = APIRouter(prefix="/api/clips", tags=["clips"])
    router.include_router(keep.create_router(store_of))

    # Registered before /{clip_id} on purpose.

    @router.get("/queue")
    def queue(request: Request):
        return services.queue_state(store_of(request))

    @router.post("/refresh")
    def refresh(request: Request):
        try:
            return services.refresh(store_of(request), blink_of(request))
        except services.ClipServiceError as exc:
            return _error(exc)

    @router.post("/sync")
    async def sync(request: Request):
        """The Sync now button: look for new clips on the USB drive."""
        live = getattr(request.app.state, "liveview", None)
        if live is not None and live.has_session():
            return _error(services.ClipServiceError(
                409, "A camera is being watched live. Try again when it ends."))
        try:
            return await services.sync(store_of(request), blink_of(request))
        except services.ClipServiceError as exc:
            return _error(exc)

    @router.get("/settings")
    def clip_settings(request: Request):
        # Registered before /{clip_id} so it is not read as an id.
        return settings_store.get_settings()

    @router.put("/settings", dependencies=[Depends(auth.require_admin)])
    async def put_clip_settings(request: Request):
        """Merge a patch over the stored thumbnail settings.

        Body: {"thumbnail": {"offset_seconds": 4, ...}}. A bad value is
        a 400 and leaves the file untouched.
        """
        from fastapi import HTTPException
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="expected a JSON body")
        try:
            return settings_store.update_settings(payload or {})
        except settings_store.SettingsError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/thumbnails/regenerate",
                 dependencies=[Depends(auth.require_admin)])
    def thumbnails_regenerate(request: Request):
        # Registered before /{clip_id} routes on purpose.
        try:
            return services.start_regeneration(store_of(request))
        except services.RegenerationRunning:
            from fastapi import HTTPException
            raise HTTPException(status_code=409,
                                detail="thumbnail regeneration already running")

    @router.get("/tags")
    def clip_tags(request: Request):
        # Registered before /{clip_id} on purpose.
        store = store_of(request)
        # origins per tag lets the filter panel draw AI-origin tags
        # dashed and user-origin tags solid (29 December decision);
        # counts give the panel its "how many clips carry this" column.
        return {"tags": services.all_tags(store),
                "origins": services.all_tag_origins(store),
                "counts": services.all_tag_counts(store)}

    @router.get("")
    @router.get("/")
    def list_clips(
        request: Request,
        camera: str = None,
        day: str = None,  # today | yesterday | older
        q: str = None,
        cached: bool = None,  # true = clips downloaded to the NAS only
        tags: str = None,  # comma-separated; clip matches any of them
        limit: int = 200,
        offset: int = 0,
    ):
        return services.list_clips(
            store_of(request), camera=camera, day=day, q=q,
            cached=cached, tags=tags, limit=limit, offset=offset,
        )

    @router.get("/share-variants")
    def share_variants_status():
        """Progress of the share-variant backfill job (Settings)."""
        return sharejob.status()

    @router.post("/share-variants", status_code=202)
    def share_variants_start(request: Request,
                             _admin: dict = Depends(auth.require_admin)):
        """Make the share variant for every cached clip that lacks one
        (admin only, like the other mutation endpoints)."""
        try:
            job = sharejob.start_backfill(store_of(request))
        except sharejob.ShareVariantJobError as exc:
            from fastapi import HTTPException
            raise HTTPException(409, str(exc))
        return JSONResponse(job.status(), status_code=202)

    @router.post("/share-variants/stop",
                 dependencies=[Depends(auth.require_admin)])
    def share_variants_stop():
        return sharejob.stop_backfill()

    @router.get("/{clip_id}")
    def clip_detail(clip_id: str, request: Request):
        try:
            return services.clip_detail(store_of(request), clip_id)
        except services.ClipServiceError as exc:
            return _error(exc)
        except ValueError:
            return _error(services.ClipServiceError(404, f"clip {clip_id} not found"))

    @router.get("/{clip_id}/thumbnail")
    def clip_thumbnail(clip_id: str, request: Request):
        try:
            path = services.thumbnail_file(store_of(request), clip_id)
        except services.ClipServiceError as exc:
            return _error(exc)
        except ValueError:
            return _error(services.ClipServiceError(404, f"clip {clip_id} not found"))
        return FileResponse(path, media_type="image/jpeg")

    @router.get("/{clip_id}/video")
    def clip_video(clip_id: str, request: Request):
        try:
            path = services.video_file(store_of(request), clip_id)
        except services.ClipServiceError as exc:
            return _error(exc)
        except ValueError:
            return _error(services.ClipServiceError(404, f"clip {clip_id} not found"))
        return FileResponse(path, media_type="video/mp4")

    @router.get("/{clip_id}/file")
    def clip_file(clip_id: str, request: Request, variant: str = None):
        """The cached clip as a download, for saving it to the user's
        own device (the Download button saves the
        clip to the device it is used from, and shares like any video
        on iOS).

        ?variant=share serves the Messages-safe <id>_share.mp4 made at
        sync time (iMessage would not send the Blink MP4 as-is). When
        the variant is missing (clip synced before the feature, or its
        sync-time transcode failed) it is made on demand; if that
        fails too, the original is served so sharing still works.

        Same caching rules as /video: 404 while the clip is not cached.
        Content-Disposition is attachment with a readable filename
        (camera and timestamp), so browsers save the file instead of
        playing it inline."""
        store = store_of(request)
        try:
            path = services.video_file(store, clip_id)
        except services.ClipServiceError as exc:
            return _error(exc)
        except ValueError:
            return _error(services.ClipServiceError(404, f"clip {clip_id} not found"))
        if (variant or "").strip().lower() == "share":
            try:
                share = store.share_path(clip_id)
            except ValueError:
                share = None
            if share is not None and not os.path.exists(share):
                # On-demand fallback: make it now so the share works
                # even for a clip the backfill has not reached.
                try:
                    transcode.make_share_variant(path, share)
                    store.update(clip_id, share_cached=True)
                    store.clear_strays(clip_id)
                except (transcode.ShareError, ValueError) as exc:
                    log.warning("on-demand share variant for clip %s "
                                "failed, serving the original: %s",
                                clip_id, exc)
            if share is not None and os.path.exists(share):
                path = share
        try:
            rec = store.get(clip_id)
        except Exception:
            rec = None
        return FileResponse(path, media_type="video/mp4",
                            filename=_download_filename(rec, clip_id))

    @router.post("/{clip_id}/download", status_code=202)
    def clip_download(clip_id: str, request: Request):
        try:
            rec, status = services.enqueue_download(store_of(request), clip_id)
        except services.ClipServiceError as exc:
            return _error(exc)
        except ValueError:
            return _error(services.ClipServiceError(404, f"clip {clip_id} not found"))
        return JSONResponse(rec, status_code=status)

    return router


def _download_filename(rec, clip_id):
    """A readable save-as name for the /file download: <camera>_
    <timestamp>.mp4, e.g. Frontdoor_2026-12-29T22_25_55.mp4
   . Camera name with spaces and other awkward
    characters removed; the clip timestamp in ISO style with the T
    kept and colons replaced by underscores. Storage names stay
    clip-id based; this is only the name the device sees."""
    cam = ""
    ts = ""
    if isinstance(rec, dict):
        cam = re.sub(r"[^A-Za-z0-9]+", "", str(rec.get("camera") or ""))
        m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})",
                     str(rec.get("timestamp") or ""))
        if m:
            ts = m.group(1).replace(":", "_")
    return f"{cam or 'clip'}_{ts or clip_id}.mp4"