"""REST endpoints for alerts.

A person's own (the signed-in user):

    GET  /api/notifications/me                 choices, ways to send, problems
    PUT  /api/notifications/me                 change some of them
    POST /api/notifications/me/test            send a test alert
    PUT  /api/notifications/me/snooze          pause one camera's alerts
    DELETE /api/notifications/me/snooze?camera=  start them again
    GET  /api/notifications/me/ai              whether the AI can be used now
    GET  /api/notifications/me/absence         what is known of each animal
    GET  /api/notifications/me/phone           what to type into the ntfy app
    POST /api/notifications/me/phone           make the ntfy account
    GET  /api/notifications/me/phone/password  show its password
    POST /api/notifications/me/phone/password  replace its password

For the whole system:

    GET  /api/notifications/settings   server and battery level
    PUT  /api/notifications/settings   change them (admin)
    GET  /api/notifications/people     who gets alerts (admin)
    GET  /api/notifications/events     recent events
    GET  /api/notifications/status     is ntfy there, can phones reach it

Wiring: from app.notifications import router; app.include_router(router)
"""

import logging
import os
import re

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel

from ..account import auth
from ..account import store as accounts
from . import (channels, delivery, ntfy, people, phones, settings_store, snooze,
               state, subjects, unusual)

log = logging.getLogger("notifications.api")

router = APIRouter(prefix="/api/notifications", tags=["notifications"])

channels.register("ntfy", "ntfy app on your phone", ntfy.send, ntfy.available,
                  ready=phones.ready, default_on=True, replaces=ntfy.replaces)


class SettingsUpdate(BaseModel):
    ntfy_url: str | None = None
    battery_threshold_pct: int | None = None


# ------------------------------------------------------------ one person

def me(user: dict = Depends(auth.require_user)) -> dict:
    if not user:  # no accounts exist yet
        raise HTTPException(status_code=401, detail="Sign in first.")
    return accounts.public_user(user)


def _remember_address(request: Request, user: dict) -> None:
    """Alert links open the app at the address this person uses."""
    host = (request.url.hostname or "").lower()
    if (host and host not in ("localhost", "testserver", "::1")
            and not host.startswith("127.")
            and re.fullmatch(r"[a-z0-9.:-]+", host)):
        people.set_extra(user["id"], "origin",
                         f"{request.url.scheme}://{request.url.netloc}")


def _mine(user: dict) -> dict:
    from ..ai import store as ai_store
    settings = people.get_settings(user["id"])
    try:
        ai = ai_store.load_settings()
        words = [w for w in ai.get("tag_vocabulary") or []
                 if w not in (ai.get("blocked_tags") or [])]
    except Exception:  # noqa: BLE001 - only used for suggestions
        words = []
    failures = state.failures(user["id"])
    return {
        "settings": settings,
        "groups": [{"id": g, "label": subjects.LABELS[g]} for g in subjects.GROUPS],
        "suggestions": subjects.suggestions(words),
        "channels": [{
            "name": c.name, "label": c.label,
            "on": channels.is_on(c, settings),
            "ready": channels.is_ready(c, user),
            "failure": failures.get(c.name)} for c in channels.usable()],
        "snoozes": snooze.active(user["id"]),
        "snooze_options": snooze.options(),
        "absence_animals": list(unusual.ANIMALS),
    }


@router.get("/me")
async def get_mine(request: Request, user: dict = Depends(me)) -> dict:
    _remember_address(request, user)
    return _mine(user)


@router.put("/me")
async def put_mine(patch: dict = Body(...), user: dict = Depends(me)) -> dict:
    try:
        people.update_settings(user["id"], patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _mine(user)


class Snooze(BaseModel):
    camera: str
    # Not a time: the server's clock decides when it ends.
    length: str


@router.put("/me/snooze")
async def start_snooze(body: Snooze, user: dict = Depends(me)) -> dict:
    try:
        snooze.start(user["id"], body.camera, body.length)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _mine(user)


@router.delete("/me/snooze")
async def end_snooze(camera: str = Query(max_length=100),
                     user: dict = Depends(me)) -> dict:
    snooze.end(user["id"], camera)
    return _mine(user)


@router.get("/me/ai")
def ai_now(user: dict = Depends(me)) -> dict:
    """The morning summary and alerts by description are only offered
    while there is an AI to ask. Not async: it may wait for the server."""
    from ..ai import connected
    from ..ai import store as ai_store
    settings = ai_store.load_settings()
    on = connected.connected()
    return {"connected": on, "can_match": on and connected.can_match(),
            "tags_new_clips": settings.get("auto_tag_new_clips", True) is not False,
            "online": ai_store.online_service(
                ai_store.resolve_model(settings)) is not None}


@router.get("/me/absence")
def absence(user: dict = Depends(me)) -> dict:
    """Not async: it reads every clip's tags."""
    return unusual.overview(user["id"])


@router.post("/me/test")
async def test_mine(user: dict = Depends(me)) -> dict:
    """Sent even in quiet hours or with alerts off: they asked for it."""
    phone = phones.get(user["id"])
    if phone:
        try:
            await phones.ensure(phone)
        except ntfy.NtfyError:
            pass  # the test itself reports it
    result = await delivery.send_test(user)
    if not result:
        raise HTTPException(status_code=400,
                            detail="There is nowhere to send alerts yet. Set up a phone first.")
    labels = {c.name: c.label for c in channels.usable()}
    return {"sent": all(why is None for why in result.values()),
            "channels": [{"name": n, "label": labels.get(n, n), "failure": why}
                         for n, why in result.items()]}


def _phone(request: Request, phone: dict | None) -> dict:
    out = {"set_up": phone is not None,
           "server": phones.server_address(request.url.hostname or ""),
           "reachable_from_phones": phones_can_connect(),
           "instant_on_iphone": phones.instant_on_iphone()}
    if phone:
        out.update(username=phone["username"], topic=phone["topic"])
    return out


@router.get("/me/phone")
async def get_phone(request: Request, user: dict = Depends(me)) -> dict:
    _remember_address(request, user)
    return _phone(request, phones.get(user["id"]))


@router.post("/me/phone")
async def set_up_phone(request: Request, user: dict = Depends(me)) -> dict:
    try:
        return _phone(request, await phones.set_up(user))
    except ntfy.NtfyError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/me/phone/password")
async def show_password(response: Response, user: dict = Depends(me)) -> dict:
    phone = phones.get(user["id"])
    if phone is None:
        raise HTTPException(status_code=404, detail="Set up a phone first.")
    response.headers["Cache-Control"] = "no-store"
    return {"password": phone["password"]}


@router.post("/me/phone/password")
async def replace_password(response: Response, user: dict = Depends(me)) -> dict:
    try:
        phone = await phones.replace_password(user)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Set up a phone first.") from exc
    except ntfy.NtfyError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    response.headers["Cache-Control"] = "no-store"
    return {"password": phone["password"]}


# ------------------------------------------------------------ everyone

def _shared() -> dict:
    """Without the stored ntfy sign-in, which no page needs."""
    settings = settings_store.get_settings()
    return {k: settings[k] for k in ("ntfy_url", "battery_threshold_pct")}


@router.get("/settings")
async def get_settings() -> dict:
    return _shared()


@router.put("/settings", dependencies=[Depends(auth.require_admin)])
async def put_settings(update: SettingsUpdate) -> dict:
    patch = update.model_dump(exclude_none=True)
    if not patch:
        raise HTTPException(status_code=400, detail="Nothing to update.")
    try:
        settings_store.update_settings(patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _shared()


@router.get("/people", dependencies=[Depends(auth.require_admin)])
async def who_gets_alerts() -> dict:
    """On or off and how, but not what each person chose."""
    out = []
    for account in accounts.list_users():
        user = accounts.public_user(account)
        settings = people.get_settings(user["id"])
        out.append({
            "name": user["name"] or user["email"], "email": user["email"],
            "disabled": user["disabled"], "enabled": settings["enabled"],
            "channels": [c.label for c in channels.for_person(user, settings)],
            "failing": bool(state.failures(user["id"]))})
    return {"people": out}


def phones_can_connect() -> bool:
    """False when the bundled ntfy server only listens on this computer
    (NTFY_BIND unset or loopback, see docker-compose.yml), so no phone
    can subscribe. Another ntfy server is assumed to be reachable."""
    url = settings_store.ntfy_url()
    if url != settings_store.DEFAULT_NTFY_URL:
        return True
    bind = os.environ.get("NTFY_BIND", "").strip() or "127.0.0.1"
    return not (bind.startswith("127.") or bind in ("localhost", "::1"))


@router.get("/events")
async def get_events(limit: int = Query(default=20, ge=1, le=state.MAX_EVENTS),
                     user: dict = Depends(auth.require_user)) -> list[dict]:
    """Recent events, newest first, with what happened for this person."""
    user = user or {}
    return state.recent_events(limit, user.get("id"), user.get("role") == "admin")


@router.get("/status")
async def status() -> dict:
    """Whether the ntfy server answers and phones could connect to it."""
    return {"ntfy_reachable": await ntfy.reachable(),
            "phones_can_connect": phones_can_connect(),
            "instant_on_iphone": phones.instant_on_iphone()}
