"""/api/restore, for admins.

  GET    /api/restore         what is happening, and how the last one went
  POST   /api/restore/upload  the zip itself, as the body
  POST   /api/restore         restore these parts of the uploaded zip
  DELETE /api/restore         forget the uploaded zip

The app restarts to finish, so that nothing is using the files that
change. Passwords and keys need the admin's own password again.
"""

import logging
import os
import shutil
import signal
import threading
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from .. import config
from ..account import auth
from ..account.check import check_own_password
from ..autobackup.places import PlaceError
from . import apply, layout, unpack

log = logging.getLogger("blinklocal.restore")
router = APIRouter(prefix="/api/restore", tags=["restore"])


class Choice(BaseModel):
    parts: list[Literal[layout.PARTS]] = Field(min_length=1, max_length=len(layout.PARTS))
    tags: Literal["keep", "replace"] = "keep"
    password: str = Field(default="", max_length=500)


def restarts_itself():
    """In the container Docker starts the app again after it stops."""
    return os.path.exists("/.dockerenv")


def restart():
    time.sleep(1.5)     # long enough for the page to hear about it
    os.kill(os.getpid(), signal.SIGTERM)


class Restore:
    def __init__(self):
        self.lock = threading.Lock()
        self.forget()

    def forget(self):
        self.state, self.found, self.problem = "idle", None, None
        self.done = self.total = 0
        self.source = None      # opens a backup folder; None for the zip

    @property
    def base(self):
        return apply.folder(config.DATA_DIR)

    @property
    def zip(self):
        return os.path.join(self.base, "upload.zip")

    def clear(self):
        for name in ("new", "ready"):
            shutil.rmtree(os.path.join(self.base, name), ignore_errors=True)
        if os.path.exists(self.zip):
            os.remove(self.zip)
        self.forget()

    def view(self):
        last = apply._load(os.path.join(self.base, "last.json"), {})
        return {"state": self.state, "found": self.found, "problem": self.problem,
                "done": self.done, "total": self.total, "last": last or None,
                "restarts": restarts_itself()}

    def claim(self, allowed, state):
        with self.lock:
            if self.state not in allowed:
                raise HTTPException(409, "A restore is already under way.")
            self.state = state

    def open(self):
        return unpack.Backup(self.source() if self.source else self.zip)

    def take(self, source):
        """Look through a backup folder in place of an uploaded zip."""
        os.makedirs(self.base, mode=0o700, exist_ok=True)
        self.claim(("idle", "found"), "uploading")
        try:
            self.clear()
            self.state, self.source = "uploading", source
            found = self.look()
        except BaseException:
            self.clear()
            raise
        self.found, self.state = found, "found"
        return self.view()

    def look(self):
        box = self.open()
        try:
            return box.summary(config.DATA_DIR)
        finally:
            box.close()

    def work(self, parts, tags):
        """Unpack, then restart. Runs in its own thread."""
        new, ready = (os.path.join(self.base, n) for n in ("new", "ready"))
        try:
            shutil.rmtree(new, ignore_errors=True)
            os.makedirs(os.path.join(new, "files"), mode=0o700)
            box = self.open()
            try:
                wanted = box.wanted(parts, config.DATA_DIR, tags)
                self.total = sum(i.file_size for i in wanted.values())

                def step(n):
                    self.done += n

                damaged = box.unpack(wanted, os.path.join(new, "files"), step)
                left_out = list(box.problems())
                clips = box.clips() if "videos" in parts else {}
            finally:
                box.close()
            unpack.write_plan(new, clips, tags=tags, made=self.found.get("made"),
                              damaged=len(damaged) + sum(
                                  layout.part_of(n) in parts for n in left_out))
            shutil.rmtree(ready, ignore_errors=True)
            os.replace(new, ready)
            if os.path.exists(self.zip):
                os.remove(self.zip)
            self.state = "restarting"
            log.warning("restore unpacked, %d files; restarting", len(wanted) - len(damaged))
            if restarts_itself():
                restart()
        except Exception as exc:  # noqa: BLE001 - told to the person
            told = isinstance(exc, (unpack.BadBackup, PlaceError))
            if not told:
                log.exception("the backup could not be unpacked")
            shutil.rmtree(new, ignore_errors=True)
            self.problem = str(exc) if told else \
                "The backup could not be unpacked. Nothing was changed."
            self.state = "found"


job = Restore()


@router.get("")
def status(_user: dict = Depends(auth.require_admin)):
    return job.view()


@router.post("/upload")
async def upload(request: Request, _user: dict = Depends(auth.require_admin)):
    # A page on another site can't send this type without asking first.
    if request.headers.get("content-type", "").split(";")[0] != "application/zip":
        raise HTTPException(415, "Choose a zip file.")
    try:
        size = int(request.headers.get("content-length") or 0)
    except ValueError:
        size = 0
    if size <= 0:
        raise HTTPException(411, "Choose a zip file that isn't empty.")
    os.makedirs(job.base, mode=0o700, exist_ok=True)
    if shutil.disk_usage(job.base).free < size * 2 + unpack.ROOM:
        raise HTTPException(507, "There isn't enough space on the server for this backup. "
                                 "It needs about twice the size of the zip.")
    job.claim(("idle", "found"), "uploading")
    try:
        job.found = job.problem = job.source = None
        got = 0
        fd = os.open(job.zip, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out:
            async for data in request.stream():
                got += len(data)
                if got > size:
                    raise unpack.BadBackup("More arrived than was promised.")
                await run_in_threadpool(out.write, data)
        if got != size:
            raise unpack.BadBackup("The zip didn't arrive whole. Try again.")
        found = await run_in_threadpool(job.look)
    except BaseException as exc:
        job.clear()
        if isinstance(exc, unpack.BadBackup):
            raise HTTPException(400, str(exc)) from exc
        raise
    job.found, job.state = found, "found"
    return job.view()


@router.post("")
def start(body: Choice, user: dict = Depends(auth.require_admin)):
    parts = set(body.parts)
    if "keys" in parts:
        check_own_password(user, body.password)
    job.claim(("found",), "unpacking")
    try:
        if not any(job.found["parts"][p]["files"] for p in parts):
            raise unpack.BadBackup("The backup has none of what you chose.")
    except BaseException as exc:
        job.state = "found"
        if isinstance(exc, unpack.BadBackup):
            raise HTTPException(400, str(exc)) from exc
        raise
    job.done = job.total = 0
    job.problem = None
    threading.Thread(target=job.work, args=(parts, body.tags), daemon=True).start()
    return job.view()


@router.delete("")
def forget(_user: dict = Depends(auth.require_admin)):
    job.claim(("idle", "found"), "uploading")
    job.clear()
    return job.view()
