"""/api/backups, for admins: automatic backups.

  GET  /api/backups          settings, the next one and how the last went
  PUT  /api/backups          when, what and which cameras
  PUT  /api/backups/place    where; saved only if it can be used
  POST /api/backups/run      back up now
  POST /api/backups/stop     stop the one that is running
  POST /api/backups/restore  look through the backup, as if it had been
                             uploaded on the Backup page
"""

import os

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, StrictBool, StrictInt
from typing import Literal

from .. import blink_client
from ..account import auth
from ..notifications import poller
from ..restore import router as restoring
from ..restore.unpack import BadBackup
from . import mirror, places, store
from .scheduler import Runner

router = APIRouter(prefix="/api/backups", tags=["backups"],
                   dependencies=[Depends(auth.require_admin)])


class Settings(BaseModel):
    on: StrictBool | None = None
    unit: Literal["days", "hours"] | None = None
    every: StrictInt | None = None
    time: str | None = Field(default=None, max_length=5)
    parts: list[Literal[store.PARTS]] | None = Field(default=None, max_length=len(store.PARTS))
    cameras: list[str] | None = Field(default=None, max_length=200)
    folders: dict[str, str] | None = Field(default=None, max_length=3)


class Place(BaseModel):
    kind: Literal["share", "folder"]
    server: str = Field(default="", max_length=253)
    share: str = Field(default="", max_length=80)
    folder: str = Field(default="", max_length=300)
    username: str = Field(default="", max_length=104)
    password: str | None = Field(default=None, max_length=256)


def names():
    return {str(c["camera_id"]): (c.get("name") or "").strip()
            for c in blink_client.session.camera_list()}


def register(app, clip_store):
    runner = Runner(clip_store, names, poller.health_event)
    app.state.autobackup = runner
    app.include_router(router)
    runner.start()
    return runner


def _runner(request):
    return request.app.state.autobackup


def view(runner):
    s, st = store.settings(), store.state()
    due = store.next_run(s, st)
    place = dict(s["place"]) if s["place"] else None
    if place:
        place.pop("id", None)
    return {"on": s["on"], "unit": s["unit"], "every": s["every"], "time": s["time"],
            "parts": s["parts"], "cameras": s["cameras"], "folders": s["folders"], "place": place,
            "password_saved": bool(store.password()),
            "folder_ready": os.path.isdir(store.folder()),
            "all_cameras": sorted({n for n in [*runner.clip_store.cameras(), *names().values()] if n},
                                  key=str.lower),
            "next": due.astimezone().isoformat() if due else None,
            "retrying": bool(due and st.get("retry_at")),
            "last_ok": st.get("last_ok"), "result": st.get("result"),
            "job": {"text": runner.text, "done": runner.done, "total": runner.total}
            if runner.running() else None}


@router.get("")
def get(request: Request):
    return view(_runner(request))


@router.put("")
def put(body: Settings, request: Request):
    patch = {k: getattr(body, k) for k in body.model_fields_set}
    if any(v is None for k, v in patch.items() if k != "cameras"):
        raise HTTPException(400, "Nothing to update.")
    try:
        store.update(patch)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return view(_runner(request))


@router.put("/place")
def put_place(body: Place, request: Request):
    runner = _runner(request)
    if runner.running():
        raise HTTPException(409, "A backup is running. Stop it first.")
    old = store.settings()["place"] or {}
    new = {"kind": body.kind}
    secret = ""
    if body.kind == "share":
        new.update({k: getattr(body, k).strip() for k in ("server", "share", "folder", "username")})
        secret = body.password
        if secret is None:
            # The saved password is only ever sent to the server it is for.
            same = all(old.get(k) == new[k] for k in ("kind", "server", "username"))
            secret = store.password() if same else ""
            if not same and store.password() and new["username"]:
                raise HTTPException(400, "Type the password again for this address and username.")
    try:
        place = store.connect(new, secret)
        try:
            new["id"] = place.prepare()
        finally:
            place.close()
    except places.PlaceError as exc:
        raise HTTPException(400, str(exc)) from exc
    with store.lock:
        store.set_password(secret)
        store.update({"place": new})
    return view(runner)


@router.post("/run")
def run(request: Request):
    runner = _runner(request)
    s = store.settings()
    if not s["place"] or not s["parts"]:
        raise HTTPException(400, "Choose where backups go and what to back up first.")
    if not runner.begin():
        raise HTTPException(409, "A backup is already running.")
    return {"ok": True}


@router.post("/stop")
def stop(request: Request):
    _runner(request).cancel()
    return {"ok": True}


@router.post("/restore")
async def restore(request: Request):
    if _runner(request).running():
        raise HTTPException(409, "A backup is running. Wait until it has finished.")
    s = store.settings()
    if not s["place"]:
        raise HTTPException(400, "Choose where backups are first.")

    def source():
        return mirror.AsZip(store.connect(s["place"]))

    try:
        return await run_in_threadpool(restoring.job.take, source)
    except (places.PlaceError, BadBackup) as exc:
        raise HTTPException(400, str(exc)) from exc
