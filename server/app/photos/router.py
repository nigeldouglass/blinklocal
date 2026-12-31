"""Regular photo endpoints. Signed-in people can look; admins choose.

GET    /api/photos                          cameras, counts and choices
PUT    /api/photos/settings                 admin
GET    /api/photos/old?keep_days&keep_daily admin: what a choice would delete
GET    /api/photos/season                   the video being made, or the last
GET    /api/photos/season/{job}/file
DELETE /api/photos/season/{job}             stop it
GET    /api/photos/{camera}/list?before&day&limit
GET    /api/photos/{camera}/days?month
GET    /api/photos/{camera}/season?from&to&at&clips    what a video would use
POST   /api/photos/{camera}/season
GET    /api/photos/{camera}/photo/{id}      with its neighbours
GET    /api/photos/{camera}/photo/{id}.jpg?small=1
DELETE /api/photos/{camera}/photo/{id}      admin
"""

import datetime as dt
import os
import re

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from ..account import auth
from . import plan, season, settings_store, store as store_mod

PAGE_MAX = 200


def _day(text, what="date"):
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text or ""):
            raise ValueError
        # Room at each end for adding a day.
        if not 2000 <= dt.date.fromisoformat(text).year <= 2200:
            raise ValueError
    except ValueError:
        raise HTTPException(400, f"That {what} is not valid.") from None
    return text


def _camera_id(text):
    if not store_mod.CAMERA_ID.fullmatch(text):
        raise HTTPException(404, "There is no camera with that address.")
    return text


def _file_name(name, rest):
    safe = re.sub(r"[^A-Za-z0-9]+", "-", name or "camera").strip("-") or "camera"
    return f"{safe}-{rest}"


def create_router(photos, runner, seasons, cameras):
    router = APIRouter(prefix="/api/photos", tags=["photos"])

    def names():
        return {str(c["camera_id"]): c.get("name") or "" for c in cameras()}

    def period(first, last, at, cid):
        first, last = _day(first), _day(last)
        if first > last:
            first, last = last, first
        last = min(last, dt.datetime.now().date().isoformat())
        first = min(first, last)
        if (dt.date.fromisoformat(last) - dt.date.fromisoformat(first)).days \
                >= season.MAX_SPAN:
            raise HTTPException(400, "Choose a period of two years or less.")
        if not settings_store.TIME.fullmatch(at or ""):
            raise HTTPException(400, "Choose a time.")
        return cid, names().get(cid, ""), first, last, at

    @router.get("")
    def overview():
        settings, now = settings_store.load(), dt.datetime.now(dt.timezone.utc)
        kept, known = photos.summary(), names()
        out = []
        # A camera taken off the account keeps its photos.
        for cid in [*known, *(c for c in kept if c not in known)]:
            cfg, has = settings_store.camera(settings, cid), kept.get(cid)
            coming = plan.upcoming(cfg, now) if cid in known else None
            out.append({
                "camera_id": cid, "name": known.get(cid) or "Camera no longer on the account",
                "on_account": cid in known,
                **{k: cfg[k] for k in ("every", "at", "from", "to")},
                "per_day": plan.per_day(cfg), "last_try": runner.last(cid),
                "next": coming.isoformat() if coming else None,
                "count": has["count"] if has else 0,
                "bytes": has["bytes"] if has else 0,
                "first": photos.describe(cid, has["first"]) if has else None,
                "last": photos.describe(cid, has["last"]) if has else None})
        return {"cameras": out, "disk_low": store_mod.disk_low(),
                "bytes": sum(c["bytes"] for c in out),
                "min_days": season.MIN_DAYS,
                **{k: settings[k] for k in settings_store.DEFAULTS}}

    @router.put("/settings", dependencies=[Depends(auth.require_admin)])
    def put_settings(patch: dict = Body(...)):
        now = dt.datetime.now(dt.timezone.utc)
        try:
            settings_store.update(patch, now, known=names())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except OSError:
            raise HTTPException(500, "The change could not be saved.") from None
        if set(patch) - {"cameras"}:
            runner.tidy_soon()
        return overview()

    @router.get("/old", dependencies=[Depends(auth.require_admin)])
    def old(keep_days: int = Query(...), keep_daily: bool = Query(...)):
        if keep_days not in settings_store.KEEP_DAYS:
            raise HTTPException(400, "Choose how long to keep photos from the list.")
        found = photos.old({**settings_store.load(), "keep_days": keep_days,
                            "keep_daily": keep_daily},
                           dt.datetime.now(dt.timezone.utc))
        return {"count": sum(map(len, found.values())), "bytes": photos.size_of(found)}

    # ---------------------------------------------------------- season

    @router.get("/season")
    def season_job():
        job = seasons.get()
        return {"job": job.public() if job else None}

    @router.delete("/season/{job_id}")
    def season_stop(job_id: str):
        seasons.cancel(job_id)
        return {"ok": True}

    @router.get("/season/{job_id}/file")
    def season_file(job_id: str):
        job = seasons.get(job_id)
        path = job.path if job else None
        if not path or not os.path.isfile(path):
            raise HTTPException(404, "That video is no longer here. Make it again.")
        return FileResponse(path, media_type="video/mp4",
                            filename=_file_name(job.name, f"{job.first}-to-{job.last}.mp4"),
                            content_disposition_type="inline",
                            headers={"Cache-Control": "private, no-store"})

    @router.get("/{camera_id}/season")
    def season_look(camera_id: str, first: str = Query(alias="from"),
                    last: str = Query(alias="to"), at: str = "12:00",
                    clips: bool = False):
        return seasons.look(*period(first, last, at, _camera_id(camera_id)), clips)

    @router.post("/{camera_id}/season", status_code=202)
    def season_start(camera_id: str, body: dict = Body(...)):
        def text(key):
            return body[key] if isinstance(body.get(key), str) else ""

        speed = body.get("speed", 5)
        if speed not in season.SPEEDS or isinstance(speed, bool):
            raise HTTPException(400, "Choose a speed from the list.")
        args = period(text("from"), text("to"), text("at"), _camera_id(camera_id))
        try:
            return seasons.start(*args, body.get("clips") is True, speed).public()
        except season.SeasonError as exc:
            raise HTTPException(400, str(exc)) from None
        except season.Busy:
            raise HTTPException(409, "Another video is being made. Try again when "
                                     "it has finished.") from None

    # ---------------------------------------------------------- photos

    @router.get("/{camera_id}/list")
    def listing(camera_id: str, before: str = "", day: str = "",
                limit: int = Query(48, ge=1, le=PAGE_MAX)):
        cid = _camera_id(camera_id)
        if before and not store_mod.PHOTO_ID.fullmatch(before):
            raise HTTPException(400, "That photo is not valid.")
        got, more = photos.page(cid, before or None, _day(day) if day else None, limit)
        return {"photos": got, "more": more}

    @router.get("/{camera_id}/days")
    def days(camera_id: str, month: str):
        _day(month + "-01", "month")
        return {"days": photos.days(_camera_id(camera_id), month)}

    def _known(camera_id, pid):
        cid = _camera_id(camera_id)
        if not store_mod.PHOTO_ID.fullmatch(pid) or not photos.has(cid, pid):
            raise HTTPException(404, "That photo is no longer here.")
        return cid

    @router.get("/{camera_id}/photo/{pid}.jpg")
    def picture(camera_id: str, pid: str, small: bool = False):
        cid = _known(camera_id, pid)
        path = photos.path(cid, pid, small=small)
        if not os.path.isfile(path):
            path = photos.path(cid, pid)     # it has no small version
        if not os.path.isfile(path):
            raise HTTPException(404, "That photo is no longer here.")
        local = photos.local(pid)
        return FileResponse(
            path, media_type="image/jpeg", content_disposition_type="inline",
            filename=_file_name(names().get(cid), f"{local:%Y-%m-%d-%H%M}.jpg"),
            headers={"Cache-Control": "private, max-age=604800"})

    @router.get("/{camera_id}/photo/{pid}")
    def one(camera_id: str, pid: str):
        return photos.beside(_known(camera_id, pid), pid)

    @router.delete("/{camera_id}/photo/{pid}",
                   dependencies=[Depends(auth.require_admin)])
    def remove(camera_id: str, pid: str):
        if not photos.delete(_known(camera_id, pid), [pid]):
            raise HTTPException(500, "The photo could not be deleted.")
        return {"ok": True}

    return router
