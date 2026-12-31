"""Several clips at once: tag them, or download them as one zip.

Favouriting several is keep.py's /api/clips/favourites, which has always
taken a list. Who may do what is the same as for one clip: anyone signed
in can add a tag, and take off a tag that a person added. Nothing here
deletes a clip or changes its video.

The zip is never written to disk. The page asks for one and gets an
address; opening it reads the clips one after another and sends them on
as they are, since video does not compress. A zip needs each file's
checksum in front of it, so a clip is read twice, which the computer's
file cache makes cheap. In return the size is known from the start and
every unzip tool can open the result.
"""

import binascii
import datetime as dt
import io
import logging
import os
import secrets
import struct
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Literal

from ..account import auth
from ..ai import service as ai

log = logging.getLogger("blinklocal.clips")

MAX_TAGGED = 1000
MAX_CLIPS = 200
MAX_BYTES = 1024 * 1024 * 1024      # plenty for clips picked by hand
KEEP_SECONDS = 10 * 60
MAX_TICKETS = 50
CHUNK = 256 * 1024
ZIP32 = 0xFFFFFFFF               # past this a zip needs its longer form

GONE = "It is not in the library any more."
NOT_HERE = "Its video is not on this server."


class Tagging(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=MAX_TAGGED)
    tag: str = Field(min_length=1, max_length=40)
    action: Literal["add", "remove"]


class Chosen(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=MAX_CLIPS)


def tag_clips(store, ids, tag, action):
    """Returns {"changed": [{id, tags, tag_origins}], "same": number that
    already had the tag, "left": [{id, reason}]}."""
    tag = tag.strip().lower()
    changed, same, left = [], 0, []
    for clip_id in dict.fromkeys(ids):
        clip = store.get(clip_id)
        if clip is None:
            left.append({"id": clip_id, "reason": GONE})
            continue
        # The id is safe as a file name only because the store knows it.
        record = ai.get_record(clip_id) or {}
        has = tag in [str(t).strip().lower() for t in record.get("tags") or []]
        origins = {str(k).lower(): v
                   for k, v in (record.get("tag_origins") or {}).items()}
        try:
            if action == "add":
                if has:
                    same += 1
                    continue
                record = ai.add_clip_tag(clip_id, tag)
            elif not has:
                left.append({"id": clip_id, "reason": "It doesn't have this tag."})
                continue
            elif origins.get(tag) != "user":
                left.append({"id": clip_id, "reason": "The AI added this tag."})
                continue
            else:
                record = ai.remove_clip_tag(clip_id, tag)
        except (ai.TaggingError, OSError, ValueError) as exc:
            log.warning("clip %s could not be tagged: %s", clip_id, exc)
            left.append({"id": clip_id, "reason": "Its tags could not be saved."})
            continue
        changed.append({"id": clip_id, "tags": record["tags"],
                        "tag_origins": record["tag_origins"]})
    return {"changed": changed, "same": same, "left": left}


# ---------- one zip ----------

def _entries(store, ids):
    """([(name, path, size, when)], left out). Names are the same as for
    a single download, with a number added when two would be equal."""
    from .router import _download_filename

    out, left, used = [], [], set()
    for clip_id in dict.fromkeys(ids):
        rec = store.get(clip_id)
        if rec is None:
            left.append({"id": clip_id, "reason": GONE})
            continue
        try:
            path = store.clip_path(clip_id)
            size = os.path.getsize(path) if rec.get("cached") else 0
        except (OSError, ValueError):
            size = 0
        if not size:
            left.append({"id": clip_id, "reason": NOT_HERE})
            continue
        stem = name = _download_filename(rec, clip_id)[:-4]
        n = 1
        while name.lower() in used:
            n += 1
            name = f"{stem}_{n}"
        used.add(name.lower())
        try:
            when = dt.datetime.fromisoformat(
                str(rec.get("timestamp")).replace("Z", "+00:00")).astimezone()
        except ValueError:
            when = dt.datetime.now()
        out.append((name + ".mp4", path, size, when))
    return out, left


def _zip64(at):
    """The extra field for a file that starts past 4 GB."""
    return struct.pack("<HHQ", 1, 8, at) if at >= ZIP32 else b""


def _ending(count, index_size, at):
    """The end of the zip, with the longer form when it is needed."""
    out = b""
    if count >= 0xFFFF or index_size >= ZIP32 or at >= ZIP32:
        out = struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0,
                          count, count, index_size, at)
        out += struct.pack("<4sIQI", b"PK\x06\x07", 0, at + index_size, 1)
    return out + struct.pack(
        "<4sHHHHIIH", b"PK\x05\x06", 0, 0, min(count, 0xFFFF),
        min(count, 0xFFFF), min(index_size, 0xFFFFFFFF),
        min(at, 0xFFFFFFFF), 0)


def zip_size(entries):
    at = index = 0
    for name, _, size, _ in entries:
        length = len(name.encode())
        index += 46 + length + len(_zip64(at))
        at += 30 + length + size
    return at + index + len(_ending(len(entries), index, at))


def _checksum(f, size):
    crc, left = 0, size
    while left:
        data = f.read(min(CHUNK, left))
        if not data:
            raise OSError("a file changed while it was being read")
        crc = binascii.crc32(data, crc)
        left -= len(data)
    f.seek(0)
    return crc


def zip_stream(entries):
    """The bytes of an uncompressed zip, exactly zip_size() of them. What
    goes in is a path or the bytes themselves. A file that has gone since
    stops the download rather than sending a zip that looks whole."""
    index, at = bytearray(), 0
    for name, source, size, when in entries:
        raw = name.encode()
        stamp = (when.hour << 11 | when.minute << 5 | when.second // 2,
                 max(0, when.year - 1980) << 9 | when.month << 5 | when.day)
        with (io.BytesIO(source) if isinstance(source, bytes)
              else open(source, "rb")) as f:
            crc = _checksum(f, size)
            # UTF-8 names, stored without compression.
            common = struct.pack("<HHHHIII", 0x800, 0, *stamp, crc, size, size)
            yield (b"PK\x03\x04" + struct.pack("<H", 20) + common
                   + struct.pack("<HH", len(raw), 0) + raw)
            left = size
            while left:
                data = f.read(min(CHUNK, left))
                if not data:
                    raise OSError("a file changed while it was being sent")
                left -= len(data)
                yield data
        extra = _zip64(at)
        version = 45 if extra else 20
        index += (b"PK\x01\x02" + struct.pack("<HH", version, version) + common
                  + struct.pack("<HHHHHII", len(raw), len(extra), 0, 0, 0, 0,
                                min(at, 0xFFFFFFFF)) + raw + extra)
        at += 30 + len(raw) + size
    yield bytes(index) + _ending(len(entries), len(index), at)


class Tickets:
    """What each zip address stands for, for a few minutes."""

    def __init__(self):
        self._lock = threading.Lock()
        self._all = {}

    def add(self, ids, user_id):
        now = time.monotonic()
        with self._lock:
            self._all = {k: v for k, v in self._all.items() if v[2] > now}
            while len(self._all) >= MAX_TICKETS:
                self._all.pop(next(iter(self._all)))
            token = secrets.token_urlsafe(16)
            self._all[token] = (ids, user_id, now + KEEP_SECONDS)
        return token

    def get(self, token, user_id):
        with self._lock:
            ids, owner, ends = self._all.get(token, ((), None, 0))
        if ends <= time.monotonic() or owner != user_id:
            return None
        return ids


def create_router():
    router = APIRouter(prefix="/api/picks", tags=["picks"])
    tickets = Tickets()

    def store_of(request):
        store = getattr(request.app.state, "clip_store", None)
        if store is None:
            raise HTTPException(503, "The clip library is not ready.")
        return store

    @router.post("/tags")
    def tags(body: Tagging, request: Request,
             _user: dict = Depends(auth.require_user)):
        if not body.tag.strip():
            raise HTTPException(400, "Type a tag.")
        return tag_clips(store_of(request), body.ids, body.tag, body.action)

    @router.post("/zip")
    def ask(body: Chosen, request: Request,
            user: dict = Depends(auth.require_user)):
        entries, left = _entries(store_of(request), body.ids)
        if not entries:
            raise HTTPException(409, "None of these clips' videos are on this "
                                     "server.")
        size = zip_size(entries)
        if size > MAX_BYTES:
            raise HTTPException(413, f"These clips come to {size / 1e9:.1f} GB. "
                                     "One download can hold 1 GB. Choose fewer "
                                     "clips.")
        left_ids = {x["id"] for x in left}
        token = tickets.add([i for i in dict.fromkeys(body.ids)
                             if i not in left_ids], user.get("id"))
        return {"url": f"/api/picks/zip/{token}", "count": len(entries),
                "size": size, "left": left}

    @router.get("/zip/{token}")
    def fetch(token: str, request: Request,
              user: dict = Depends(auth.require_user)):
        ids = tickets.get(token, user.get("id"))
        if ids is None:
            raise HTTPException(404, "This download has expired. Choose the "
                                     "clips again.")
        entries, _ = _entries(store_of(request), ids)
        if not entries:
            raise HTTPException(404, "These clips are no longer on this server.")
        name = f"Blink_clips_{dt.date.today().isoformat()}.zip"
        return StreamingResponse(
            zip_stream(entries), media_type="application/zip",
            headers={"Content-Length": str(zip_size(entries)),
                     "Content-Disposition": f'attachment; filename="{name}"',
                     "Cache-Control": "no-store"})

    return router
