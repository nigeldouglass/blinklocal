"""REST endpoints for AI tagging. Wire into main.py with:

    from .ai import router as ai_router
    app.include_router(ai_router)

Endpoints (all under /api/ai):

    GET    /settings                current settings (no raw keys)
    PUT    /settings                partial update of settings (admin)
    GET    /models                  configured models
    POST   /models                  add a model (admin)
    PATCH  /models/{name}           change a model (admin)
    DELETE /models/{name}           remove a model (admin)
    POST   /models/{name}/test      show the model a picture and see if it can
                                    read it (admin)
    POST   /models/available        the models a service or AI server lists
                                    (admin)
    POST   /search                  clips like a description, best first
    POST   /tag/{clip_id}           run tagging on one clip (tags are
                                    applied with origin "ai")
    POST   /refresh/{clip_id}       redo one clip's tags and summary
                                    (refresh mode: prior tags and
                                    summary go into the prompt)
    GET    /tags                    the tag vocabulary
    GET    /clips/{clip_id}/metadata  stored metadata for a clip
    GET    /clips/{clip_id}/suggestions  tag suggestions (?status=pending)
    POST   /clips/{clip_id}/suggestions/{tag}/accept   accept a suggestion
    POST   /clips/{clip_id}/suggestions/{tag}/dismiss  dismiss a suggestion
    POST   /clips/{clip_id}/tags    add a tag the user set (origin "user")
    DELETE /clips/{clip_id}/tags/{tag}  remove an applied tag
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import List, Optional

from ..account import auth

from . import (backfill, embed, gate, learn_api, models, search, service,
               store)

log = logging.getLogger("blinklocal.ai")

router = APIRouter(prefix="/api/ai", tags=["ai"])
router.include_router(learn_api.router)


class TagRequest(BaseModel):
    """Never a file path: the server finds the clip's files from its id."""
    camera: Optional[str] = None
    timestamp: Optional[str] = None
    # "thumbnail" or "full_clip"; default comes from the AI settings.
    frame_mode: Optional[str] = None


class BackfillRequest(BaseModel):
    frame_mode: Optional[str] = None
    # How many clips are in flight at once. Left out, the job uses the
    # download worker's concurrency (CLIPS_DOWNLOAD_CONCURRENCY, 1-4).
    workers: Optional[int] = None
    # "backfill" (clips with no tags yet), "refresh" (every clip, the
    # tags and summary already on each one passed to the model) or
    # "redo" (every clip, tagged fresh).
    mode: Optional[str] = "backfill"
    # Only these clips, chosen in the Library. Left out, all of them.
    ids: Optional[List[str]] = Field(default=None, min_length=1,
                                     max_length=1000)


class ModelRequest(BaseModel):
    name: str
    provider: str = ""
    service: str = ""               # a key of store.ONLINE_SERVICES, or home
    endpoint: str = ""
    api_key_env_ref: str = ""
    api_key: Optional[str] = None   # stored in api_keys.env, never settings.json


class ModelChange(BaseModel):
    """The fields to change; anything left out stays as it is."""
    name: Optional[str] = None
    provider: Optional[str] = None
    service: Optional[str] = None
    endpoint: Optional[str] = None
    api_key_env_ref: Optional[str] = None
    api_key: Optional[str] = None


def _settings_error(exc):
    raise HTTPException(status_code=400, detail=str(exc))


# --- settings --------------------------------------------------------------

@router.get("/settings")
def get_settings():
    s = store.load_settings()
    return {**s, "effective_mode": service.effective_mode(s),
            # How many tags are being produced right now, out of the
            # tag_concurrency limit, for the settings screen.
            "tag_gate": gate.status(),
            "services": [{"id": k, "label": v["label"]}
                         for k, v in store.ONLINE_SERVICES.items()]}


@router.put("/settings")
def put_settings(changes: dict = Body(...),
                 _admin: dict = Depends(auth.require_admin)):
    try:
        return store.update_settings(changes)
    except store.SettingsError as exc:
        _settings_error(exc)


# --- models -----------------------------------------------------------------

@router.get("/models")
def list_models():
    s = store.load_settings()
    return {"models": s["models"], "default_model": s["default_model"]}


@router.post("/models", status_code=201)
def add_model(model: ModelRequest,
              _admin: dict = Depends(auth.require_admin)):
    try:
        return store.add_model(model.model_dump())
    except store.SettingsError as exc:
        _settings_error(exc)


# Names can hold slashes ("mlx-community/Qwen3-VL-8B"), hence :path.
@router.patch("/models/{name:path}")
def change_model(name: str, changes: ModelChange,
                 _admin: dict = Depends(auth.require_admin)):
    try:
        return store.update_model(name, changes.model_dump(exclude_none=True))
    except store.SettingsError as exc:
        _settings_error(exc)


@router.delete("/models/{name:path}")
def delete_model(name: str, _admin: dict = Depends(auth.require_admin)):
    try:
        store.remove_model(name)
        return {"ok": True}
    except store.SettingsError as exc:
        _settings_error(exc)


@router.post("/models/{name:path}/test")
def test_model(name: str, _admin: dict = Depends(auth.require_admin)):
    """Show the model a picture of a number and report whether it answers
    and can read it, in words for the settings page."""
    s = store.load_settings()
    model = store.get_model(name, s)
    if not model:
        raise HTTPException(status_code=404, detail=f"No model named '{name}'")
    if not (store.online_service(model) or model["endpoint"]
            or s["ai_server_url"]):
        raise HTTPException(status_code=400,
                            detail="Set the AI server address first")
    try:
        if name == s["search_model"]:
            return embed.test_model(model, s)
        return models.test_model(model, s)
    except service.TaggingError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


class ModelListRequest(BaseModel):
    """What the add or edit form has in it so far; nothing here is saved."""
    service: str = ""
    endpoint: str = ""
    api_key: str = ""
    name: str = ""          # the model being edited, for its saved key


@router.post("/models/available")
def available_models(req: ModelListRequest,
                     _admin: dict = Depends(auth.require_admin)):
    """The models the service or AI server itself reports."""
    try:
        return {"models": models.list_models(req.service, req.endpoint,
                                             req.api_key, req.name)}
    except store.SettingsError as exc:
        _settings_error(exc)
    except models.ModelListError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# --- search by description ---------------------------------------------------

class SearchRequest(BaseModel):
    q: str = Field(max_length=200)


# A POST so that what someone searched for isn't written to the access log.
@router.post("/search")
def search_clips(req: SearchRequest):
    """Clips like the description, best first. Nothing leaves home."""
    clip_store = _CLIP_STORE["store"] or backfill.FileClipIndex()
    return search.search(req.q, clip_store.all_clips())


# --- tagging ----------------------------------------------------------------

def _clip_for(clip_id, req):
    """The clip to tag. The page only sends its id, so the camera and time
    come from the clip list; corrections are kept for each camera."""
    clip_store = _CLIP_STORE["store"]
    known = (clip_store.get(clip_id) if clip_store else None) or {}
    clip = {"id": clip_id, "camera": req.camera or known.get("camera"),
            "timestamp": req.timestamp or known.get("timestamp")}
    return clip


def _need_ai():
    """The pages hide these actions without an AI; an old page may not."""
    if not service.is_set_up():
        raise HTTPException(
            status_code=409,
            detail="No AI is set up on this server, so it can't look at clips. "
                   "An admin can add one in Settings, under AI server.")


@router.post("/tag/{clip_id}")
def tag_clip(clip_id: str, req: Optional[TagRequest] = Body(default=None)):
    """Tag one clip (the button on a clip's page).

    Deliberately a plain function, not async: tagging waits for a slot
    in the tagging gate (gate.py) so the AI server never gets more than
    tag_concurrency requests at once, and a wait has to happen off the
    event loop. FastAPI runs a non-async endpoint in its thread pool,
    which is where the wait belongs. service.tag_clip does the same work
    as tag_clip_async, in this thread.
    """
    _need_ai()
    req = req or TagRequest()
    clip = _clip_for(clip_id, req)
    try:
        with gate.gated():
            return service.tag_clip(clip, None,
                                    False, req.frame_mode)
    except service.TaggingError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/refresh/{clip_id}")
def refresh_clip(clip_id: str, req: Optional[TagRequest] = Body(default=None)):
    """Redo one clip's tags and summary (the detail page's button).

    The same model call as /tag/{clip_id}, but in refresh mode: the
    tags and summary the clip already carries are passed into the
    prompt and the model is asked to improve or replace them, under the
    current frame mode. Same gate, so a clip refresh counts against
    tag_concurrency like any other tagging call. Refresh mode is the
    one place prior context is sent: /tag and the backfill/redo jobs
    start from a clean slate.
    """
    _need_ai()
    req = req or TagRequest()
    clip = _clip_for(clip_id, req)
    meta = service.get_record(clip_id) or {}
    prior_tags = meta.get("tags") or []
    prior_summary = str(meta.get("summary") or "").strip() or None
    try:
        with gate.gated():
            return service.tag_clip(clip, None,
                                    False, req.frame_mode,
                                    existing_tags=prior_tags,
                                    existing_summary=prior_summary)
    except service.TaggingError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# --- backfill (batch tagging of untagged clips) -----------------------------------
# The clip library's store, set by register_ai() from app.state so the
# backfill can walk the index without a request.

_CLIP_STORE = {"store": None}


def set_clip_store(clip_store):
    _CLIP_STORE["store"] = clip_store


@router.get("/backfill")
def backfill_status():
    return backfill.status()


@router.post("/backfill", status_code=201)
def backfill_start(body: BackfillRequest = Body(default=None),
                  _admin: dict = Depends(auth.require_admin)):
    """Run a tagging pass over the clip index. Several clips are in
    flight at once through the existing download worker, and the tagging
    calls go through the bounded gate in gate.py. Admin only.

    mode "backfill" (default) tags the clips with no tags yet; mode
    "refresh" goes through every clip and passes the tags and summary
    already on it to the model, which adds what is missing; mode "redo"
    re-queues every clip's download even when a cached copy exists and
    tags every clip fresh.
    """
    req = body or BackfillRequest()
    mode = (req.mode or backfill.MODE_BACKFILL).strip().lower()
    if mode not in backfill.MODES:
        raise HTTPException(
            status_code=400,
            detail=f"mode must be one of {', '.join(backfill.MODES)}")
    _need_ai()
    clip_store = _CLIP_STORE["store"]
    if clip_store is None:
        # main.py wires only the router, so no ClipStore is set: fall
        # back to reading the index file straight from disk.
        clip_store = backfill.FileClipIndex()
    try:
        job = backfill.start_backfill(clip_store, frame_mode=req.frame_mode,
                                      workers=req.workers, mode=mode,
                                      only=req.ids)
    except backfill.BackfillError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return job.status()


@router.post("/backfill/stop")
def backfill_stop(_admin: dict = Depends(auth.require_admin)):
    try:
        backfill.stop_backfill()
    except backfill.BackfillError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return backfill.status()


@router.get("/tags")
def get_tags():
    return {"vocabulary": store.load_settings()["tag_vocabulary"]}


@router.get("/clips/{clip_id}/metadata")
def clip_metadata(clip_id: str):
    """The stored tagging result: summary, applied tags, suggestions."""
    record = service.get_record(clip_id)
    if record is None:
        raise HTTPException(status_code=404,
                            detail=f"No metadata for clip '{clip_id}'")
    return record


@router.get("/clips/{clip_id}/suggestions")
def clip_suggestions(clip_id: str, status: Optional[str] = None):
    """Tag suggestions for a clip: pending, accepted or dismissed.
    Pass ?status=pending for just the ones awaiting a decision."""
    try:
        return service.list_suggestions(clip_id, status)
    except service.TaggingError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/clips/{clip_id}/suggestions/{tag}/accept")
def accept_suggestion(clip_id: str, tag: str):
    """Accept a pending suggestion: the tag becomes an applied tag."""
    try:
        return service.accept_suggestion(clip_id, tag)
    except service.TaggingError as exc:
        code = 404 if "no tagging record" in str(exc) or "No suggestion" in str(exc) else 409
        raise HTTPException(status_code=code, detail=str(exc))


@router.post("/clips/{clip_id}/suggestions/{tag}/dismiss")
def dismiss_suggestion(clip_id: str, tag: str):
    """Dismiss a pending suggestion; it is not offered again."""
    try:
        return service.dismiss_suggestion(clip_id, tag)
    except service.TaggingError as exc:
        code = 404 if "no tagging record" in str(exc) or "No suggestion" in str(exc) else 409
        raise HTTPException(status_code=code, detail=str(exc))


class ClipTagRequest(BaseModel):
    tag: str = ""


@router.post("/clips/{clip_id}/tags")
def add_clip_tag(clip_id: str, payload: ClipTagRequest = Body(default=None)):
    """Add a tag the user set on the clip; stored with origin "user".
    Creates the clip's tagging record when it was never tagged."""
    try:
        return service.add_clip_tag(clip_id, (payload.tag if payload else ""))
    except service.TaggingError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/clips/{clip_id}/tags/{tag}")
def remove_clip_tag(clip_id: str, tag: str):
    """Remove an applied tag (AI's or the user's) from the clip."""
    try:
        return service.remove_clip_tag(clip_id, tag)
    except service.TaggingError as exc:
        code = 404 if "no tagging record" in str(exc) else 409
        raise HTTPException(status_code=code, detail=str(exc))