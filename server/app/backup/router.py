"""/api/backup, for admins.

  GET  /api/backup          the cameras, and how much each choice comes to
  POST /api/backup          choose what goes in; gives an address
  GET  /api/backup/{token}  the zip, for ten minutes, for the same person

A backup with passwords and keys asks for the admin's own password again,
so that a phone left unlocked is not enough to take them.
"""

import datetime as dt
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import blink_client
from ..account import auth
from ..account.check import check_own_password
from ..clips.picks import Tickets, zip_size, zip_stream
from . import contents

log = logging.getLogger("blinklocal.backup")
router = APIRouter(prefix="/api/backup", tags=["backup"])
tickets = Tickets()


class Choice(BaseModel):
    parts: list[Literal[contents.PARTS]] = Field(min_length=1, max_length=len(contents.PARTS))
    cameras: list[str] | None = Field(default=None, max_length=200)
    password: str = Field(default="", max_length=500)


def _store(request):
    store = getattr(request.app.state, "clip_store", None)
    if store is None:
        raise HTTPException(503, "The clip library is not ready.")
    return store


def _names():
    return {str(c["camera_id"]): (c.get("name") or "").strip()
            for c in blink_client.session.camera_list()}


@router.get("")
def sizes(request: Request, _user: dict = Depends(auth.require_admin)):
    store, names = _store(request), _names()
    cameras = sorted({n for n in [*store.cameras(), *names.values()] if n}, key=str.lower)

    def measure(chosen, parts):
        box = contents.Contents(store, names, chosen)
        return {p: {"files": len(f), "bytes": sum(x[2] for x in f)}
                for p in parts for f in [box.files(p)]}

    return {"parts": measure(None, contents.PARTS),
            "cameras": [{"name": n, "parts": measure([n], sorted(contents.WITH_CAMERAS))}
                        for n in cameras]}


@router.post("")
def ask(body: Choice, request: Request, user: dict = Depends(auth.require_admin)):
    parts = set(body.parts)
    if body.cameras == [] and parts & contents.WITH_CAMERAS:
        raise HTTPException(400, "Choose at least one camera.")
    if "keys" in parts:
        check_own_password(user, body.password)
    box = contents.Contents(_store(request), _names(), body.cameras, "keys" in parts)
    if not any(box.files(p) for p in parts):
        raise HTTPException(409, "There is nothing to back up in what you chose.")
    found = contents.entries(box, parts)
    token = tickets.add((sorted(parts), body.cameras), user.get("id"))
    return {"url": f"/api/backup/{token}", "files": len(found), "size": zip_size(found)}


@router.get("/{token}")
def fetch(token: str, request: Request, user: dict = Depends(auth.require_admin)):
    choice = tickets.get(token, user.get("id"))
    if not choice:
        raise HTTPException(404, "This download has expired. Make the backup again.")
    parts, cameras = choice
    box = contents.Contents(_store(request), _names(), cameras, "keys" in parts)
    found = contents.entries(box, parts)
    log.info("backup started: %s, %d files, passwords and keys %s", ", ".join(parts),
             len(found), "included" if "keys" in parts else "left out")
    name = f"BlinkLocal_backup_{dt.date.today().isoformat()}.zip"
    return StreamingResponse(
        zip_stream(found), media_type="application/zip",
        headers={"Content-Length": str(zip_size(found)),
                 "Content-Disposition": f'attachment; filename="{name}"',
                 "Cache-Control": "no-store"})
