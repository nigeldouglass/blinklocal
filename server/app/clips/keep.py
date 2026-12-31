"""Favourites, and what happens to a clip that has gone from the USB drive.

The app never deletes a copy by itself. When clips leave the drive an
admin is asked once per batch whether to keep this server's copies; the
answer "keep" stays on the clip's record. Everything here touches only
the app's own files, never the drive.

A favourite belongs to the household: anyone signed in can set or clear
it, and the record says who and when. Cache cleanup keeps favourites
and nothing here will delete one.

On a clip's index record:
  favourite   {"by", "user_id", "at"}
  keep_copy   {"by", "user_id", "at"}   the answer to the question
  gone_at, gone_lost, gone_of           set by ClipStore.merge_manifest
"""

import datetime as dt
import logging
import os

from pydantic import BaseModel, Field, StrictBool

from ..account import auth
from . import services, store as store_mod

log = logging.getLogger("blinklocal.clips")

# Losing this many clips, and this share of the drive, within a day looks
# like the drive itself went, not like someone tidying up.
MASS_MIN = 5
MASS_SHARE = 0.25

BUSY = (store_mod.STATE_QUEUED, store_mod.STATE_DOWNLOADING)


class Favourites(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=5000)
    on: StrictBool


class Chosen(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=5000)
    # True once the page has warned that much of the drive went at once.
    mass_seen: StrictBool = False


def _stamp(user):
    user = user or {}
    name = str(user.get("name") or "").strip()
    return {"by": name or str(user.get("email") or "").split("@")[0],
            "user_id": user.get("id"),
            "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}


def made_here(rec):
    """True for a clip this app recorded, which was never on the drive."""
    return bool(rec.get("source") or rec.get("event") == "Live view"
                or str(rec.get("id")).startswith("live"))


def is_waiting(store, rec):
    """True when the owner still has to say what happens to this copy."""
    return refusal(store, rec) is None and not rec.get("keep_copy") \
        and not made_here(rec)


def refusal(store, rec):
    """Why this clip's copy must not be deleted, or None when it may be."""
    if rec.get("in_manifest") is not False:
        return "It is on the USB drive."
    if rec.get("favourite"):
        return "It is a favourite. Take the star off first."
    if rec.get("state") in BUSY:
        return "It is being copied to this server."
    try:
        if not os.path.isfile(store.clip_path(rec["id"])):
            return "This server has no copy of it."
    except ValueError:
        return "Its number is not valid."
    return None


def _is_mass(lost, of):
    return lost >= MASS_MIN and of > 0 and lost / of >= MASS_SHARE


def _loss(waiting, everything):
    """(lost, of) for the largest loss the waiting clips were part of.
    Clips marked before the app noted this count as one loss."""
    losses = [(r.get("gone_lost") or 0, r.get("gone_of") or 0)
              for r in waiting if r.get("gone_of")]
    undated = sum(1 for r in waiting if not r.get("gone_of"))
    if undated:
        on_drive = sum(1 for r in everything if r.get("in_manifest") is True)
        losses.append((undated, undated + on_drive))
    return max(losses, key=lambda x: x[0] / x[1], default=(0, 0))


def gone(store):
    everything = store.all_clips()
    waiting = [r for r in everything if is_waiting(store, r)]
    lost, of = _loss(waiting, everything)
    size = 0
    for rec in waiting:
        for path in (store.clip_path(rec["id"]), store.share_path(rec["id"])):
            try:
                size += os.path.getsize(path)
            except OSError:
                pass
    return {"count": len(waiting), "size_label": store_mod.bytes_label(size),
            "mass": _is_mass(lost, of), "lost": lost, "of": of,
            "waiting": waiting}


def gone_page(store):
    out = gone(store)
    maps = (services._ai_tag_map(), services._ai_tag_origins(),
            services._ai_summaries())
    out["clips"] = [services._with_tags(r, *maps) for r in out.pop("waiting")]
    return out


def set_favourites(store, ids, on, user):
    changed = store.mark(ids, "favourite", _stamp(user) if on else None)
    if on:
        for rec in changed:
            # A favourite is kept here, so it needs a copy here.
            if not rec.get("cached") and rec.get("in_manifest") is not False:
                store.enqueue(rec["id"])
    return [store.get(r["id"]) or r for r in changed]


def _delete(store, clip_id, why_not):
    """Delete one clip's copy with everything the app holds about it.
    Returns None, or the reason it was left alone."""
    if not store_mod.is_valid_clip_id(clip_id):
        return "Its number is not valid."
    try:
        reason = store.remove(clip_id, why_not)
    except (OSError, ValueError) as exc:
        log.warning("clip %s could not be deleted: %s", clip_id, exc)
        return "Its files could not be deleted."
    if reason is None:
        # Imported here: the clips module does not need the AI to load.
        from ..ai import service as ai
        ai.forget_clip(clip_id, lambda: store.get(clip_id) is None)
    return reason


def delete_gone(store, ids, user, mass_seen=False):
    """Delete the copies of clips that have gone from the drive. Each one
    is checked again at the moment it goes."""
    ids = list(dict.fromkeys(ids))
    now = gone(store)
    if now["mass"] and not mass_seen:
        raise services.ClipServiceError(
            409, "Many clips went from the drive at the same time. "
                 "Check the list again before deleting.")

    def why_not(rec):
        if made_here(rec):
            return "It was recorded in this app."
        if rec.get("keep_copy"):
            return "Someone has chosen to keep it."
        return refusal(store, rec)

    deleted, left = [], []
    for clip_id in ids:
        reason = _delete(store, clip_id, why_not)
        if reason is None:
            deleted.append(clip_id)
        else:
            left.append({"id": clip_id, "reason": reason})
    log.info("%s deleted this server's copy of %d clip(s) that had gone from "
             "the drive: %s", (user or {}).get("email") or "admin",
             len(deleted), ", ".join(deleted) or "none")
    return {"deleted": deleted, "left": left}


def delete_copy(store, clip_id, user):
    """Delete one clip that is not on the drive: recorded in the app, or
    gone from the drive and kept until now."""
    services._require_clip(store, clip_id)
    reason = _delete(store, clip_id, lambda rec: refusal(store, rec))
    if reason:
        raise services.ClipServiceError(409, "This clip was not deleted. " + reason)
    log.info("%s deleted clip %s from this server",
             (user or {}).get("email") or "admin", clip_id)
    return {"deleted": [clip_id]}


def create_router(store_of):
    """Routes joined to the front of the /api/clips router, so /gone is
    not read as a clip id."""
    from fastapi import APIRouter, Depends, HTTPException, Request

    router = APIRouter()

    @router.put("/favourites")
    def favourites(body: Favourites, request: Request,
                   user: dict = Depends(auth.require_user)):
        changed = set_favourites(store_of(request), body.ids, body.on, user)
        if not changed:
            raise HTTPException(404, "That clip is not in the library any more.")
        return {"clips": [{"id": r["id"], "favourite": r.get("favourite")}
                          for r in changed]}

    @router.get("/gone")
    def list_gone(request: Request, _admin: dict = Depends(auth.require_admin)):
        return gone_page(store_of(request))

    @router.post("/gone/keep")
    def keep(body: Chosen, request: Request,
             admin: dict = Depends(auth.require_admin)):
        store = store_of(request)
        kept = store.mark(body.ids, "keep_copy", _stamp(admin),
                          only=lambda r: is_waiting(store, r))
        return {"kept": [r["id"] for r in kept]}

    @router.post("/gone/delete")
    def delete(body: Chosen, request: Request,
               admin: dict = Depends(auth.require_admin)):
        try:
            return delete_gone(store_of(request), body.ids, admin, body.mass_seen)
        except services.ClipServiceError as exc:
            raise HTTPException(exc.status, exc.message)

    @router.delete("/{clip_id}")
    def delete_one(clip_id: str, request: Request,
                   admin: dict = Depends(auth.require_admin)):
        try:
            return delete_copy(store_of(request), clip_id, admin)
        except services.ClipServiceError as exc:
            raise HTTPException(exc.status, exc.message)

    return router
