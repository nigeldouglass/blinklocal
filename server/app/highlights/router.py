"""/api/highlights: the videos, making one, and the admin's settings.

Anyone signed in can watch, share and make them. A build is stopped by
whoever asked for it, or by an admin.
"""

import datetime
import os

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from ..account import auth
from . import build, picking, shelf as shelf_mod

DAYS_LISTED = 14


def create_router(maker):
    router = APIRouter(prefix="/api/highlights", tags=["highlights"])
    shelf = maker.shelf

    def person(request: Request):
        return auth.current_user(request) or {}

    def job_for(user):
        job = maker.job
        if job is None:
            return None
        return {**job.public(), "can_stop": job.running() and (
            user.get("role") == "admin"
            or (job.by is not None and job.by == user.get("id")))}

    def public(video):
        """A part links to its clip only while the clip is still here."""
        return {**video, "parts": [
            {**p, "clip": p["clip"] if maker.store.get(p["clip"]) else None}
            for p in video["parts"]]}

    def video_or_404(video_id):
        video = shelf.get(video_id)
        if video is None:
            raise HTTPException(404, "That video is no longer here.")
        return video

    @router.get("")
    def overview(request: Request):
        """The last two weeks, day by day, with any older videos kept."""
        videos = {v["id"]: public(v) for v in shelf.videos()}
        listed = []
        for kind in picking.KINDS:
            latest = picking.current(kind)
            by_day = picking.candidates(maker.store, kind)
            days = {latest - datetime.timedelta(days=n)
                    for n in range(DAYS_LISTED)}
            days |= {datetime.date.fromisoformat(v["date"])
                     for v in videos.values() if v["kind"] == kind}
            for day in days:
                found = by_day.get(day, [])
                here = sum(c["here"] for c in found)
                enough = here >= picking.MIN_CLIPS
                video_id = shelf_mod.make_id(kind, day)
                listed.append({
                    "id": video_id, "kind": kind, "date": day.isoformat(),
                    "now": day == latest, "clips": here, "enough": enough,
                    "why": "" if enough else build.too_little(
                        here, len(found) - here),
                    "video": videos.get(video_id)})
        listed.sort(key=lambda d: (d["date"], d["kind"]), reverse=True)
        return {"days": listed, "job": job_for(person(request))}

    @router.get("/latest")
    def latest():
        """For Home: the newest video there is, if any."""
        videos = shelf.videos()
        return {"video": {k: v for k, v in videos[0].items() if k != "parts"}
                if videos else None}

    @router.post("")
    def make(request: Request, payload: dict = Body(...)):
        try:
            kind = shelf_mod.kind_from(payload.get("kind"))
            day = shelf_mod.day_from(payload.get("date"))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if day > picking.current(kind):
            raise HTTPException(400, "That day hasn't come yet.")
        user = person(request)
        try:
            maker.start(kind, day, user.get("id"))
        except build.Busy:
            raise HTTPException(409, "Another highlights video is being made. "
                                     "Try again when it has finished.")
        return JSONResponse(job_for(user), status_code=202)

    @router.get("/job")
    def job(request: Request):
        return {"job": job_for(person(request))}

    @router.delete("/job")
    def stop(request: Request):
        now = job_for(person(request))
        if now and now["state"] == "working":
            if not now["can_stop"]:
                raise HTTPException(403, "Only an admin, or the person who "
                                         "asked for this video, can stop it.")
            maker.stop()
        return {"ok": True}

    def settings_out():
        return {**{k: v for k, v in shelf.settings().items() if k != "last_run"},
                "used": shelf.used(), "videos": len(shelf.videos())}

    @router.get("/settings")
    def get_settings():
        return settings_out()

    @router.put("/settings")
    def put_settings(payload: dict = Body(...),
                     _admin: dict = Depends(auth.require_admin)):
        try:
            if "last_run" in payload:
                raise ValueError("That setting is not known.")
            shelf.save_settings(payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        shelf.tidy()
        return settings_out()

    @router.get("/{video_id}/file")
    def video_file(video_id: str, download: bool = False):
        video = video_or_404(video_id)
        name = f"Highlights_{video['date']}" + (
            "_night" if video["kind"] == picking.NIGHT else "") + ".mp4"
        return FileResponse(
            shelf.path(video_id, ".mp4"), media_type="video/mp4", filename=name,
            content_disposition_type="attachment" if download else "inline",
            headers={"Cache-Control": "private, no-cache"})

    @router.get("/{video_id}/picture")
    def picture(video_id: str):
        video_or_404(video_id)
        path = shelf.path(video_id, ".jpg")
        if not os.path.exists(path):
            raise HTTPException(404, "There is no picture for this video.")
        return FileResponse(path, media_type="image/jpeg",
                            headers={"Cache-Control": "private, no-cache"})

    return router
