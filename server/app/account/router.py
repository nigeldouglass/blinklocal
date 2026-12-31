"""REST endpoints for accounts and global settings.

Sign-in (the plan's per-user accounts):

    POST /api/auth/login            email + password, sets the cookie
    POST /api/auth/logout           ends this session
    GET  /api/auth/me               who am I, or {authenticated: false}
    POST /api/auth/password         change my own password

Admin user management (enforce_auth on, admin role):

    GET    /api/auth/users          list accounts (no password data)
    POST   /api/auth/users          create {email, password, name?, role?}
    PATCH  /api/auth/users/{id}     {name?, role?, disabled?, password?}
    DELETE /api/auth/users/{id}     delete an account

The shared Blink session:

    GET  /api/account/status        logged in?, masked email, OTP, error
    POST /api/account/relogin       drop tokens and log in again {otp?}
    POST /api/account/relogin       fresh (no otp): admin; otp against a
                                   pending sign-in: any signed-in user

Global app settings (the "app" key of data/settings.json):

    GET  /api/settings              current settings
    PUT  /api/settings              replace fields (partial allowed, admin)

Wiring: register_account(app) from app.account,
or here directly with app.include_router(router).
"""

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Body, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import auth, blink_status, leaving, sessions, settings_store, store

router = APIRouter(tags=["account"])


# --- request bodies -----------------------------------------------------------


class LoginBody(BaseModel):
    email: str = ""
    password: str = ""


# Passwords are Any, with a default, and checked in store.py: FastAPI's own
# answer to a bad request repeats what was sent, password included.


class UserCreate(BaseModel):
    email: str = ""
    password: Any = ""
    name: str = ""
    role: str = "user"


class UserPatch(BaseModel):
    name: str | None = None
    role: str | None = None
    disabled: bool | None = None
    password: Any = None


class PasswordChange(BaseModel):
    current_password: Any = ""
    new_password: Any = ""


class ReloginBody(BaseModel):
    otp: str | None = None
    # From the sign-in form on Home, when .env has none. Not saved.
    email: str | None = Field(default=None, max_length=254)
    password: str | None = Field(default=None, max_length=256, repr=False)
    new_code: bool = False


# --- sign-in --------------------------------------------------------------------


@router.post("/api/auth/login")
async def login(body: LoginBody, request: Request):
    try:
        user, token = auth.login(body.email, body.password, request)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    settings = settings_store.get_settings()
    response = JSONResponse({"ok": True, "user": user})
    response.set_cookie(
        sessions.COOKIE_NAME,
        token,
        max_age=settings["session_days"] * 86400,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/api/auth/logout")
async def logout(request: Request):
    token = request.cookies.get(sessions.COOKIE_NAME, "")
    if token:
        sessions.destroy_session(token)
    response = JSONResponse({"ok": True})
    response.delete_cookie(sessions.COOKIE_NAME, path="/")
    return response


@router.get("/api/auth/me")
async def me(request: Request):
    user = auth.current_user(request)
    if user is None:
        return {"authenticated": False, "gate_active": auth.gate_active()}
    return {"authenticated": True, "user": store.public_user(user), "gate_active": auth.gate_active()}


@router.put("/api/auth/preferences")
async def set_preferences(request: Request, patch: dict = Body(...)):
    user = auth.require_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Sign in first.")
    try:
        return store.public_user(store.set_preferences(user["id"], patch))["preferences"]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/auth/password")
async def change_password(body: PasswordChange, request: Request):
    user = auth.require_user(request)
    if not user:  # gate off and nobody signed in
        raise HTTPException(status_code=401, detail="Sign in first.")
    # Counted per account, so that someone at an unlocked phone can't try
    # passwords for ever, and nobody else is locked out by it.
    key = "password:" + user["id"]
    try:
        auth.check_not_locked_out(key)
    except ValueError as exc:
        raise HTTPException(status_code=429, detail=str(exc).replace("sign-ins", "tries")) from exc
    full = store.get_user(user["id"])
    current = body.current_password
    if full is None or not isinstance(current, str) or not store.verify_password(current, full["password"]):
        auth.record_failed_attempt(key)
        raise HTTPException(status_code=403, detail="Current password is not correct.")
    auth.clear_attempts(key)
    try:
        store.update_user(user["id"], {"password": body.new_password})
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # End this user's other sessions so a stolen session cannot outlive
    # a password change. The caller's own session stays valid.
    token = request.cookies.get(sessions.COOKIE_NAME, "")
    sessions.destroy_other_sessions(token, user["id"])
    return {"ok": True}


# --- admin user management ---------------------------------------------------------


@router.get("/api/auth/users")
async def list_users(request: Request):
    auth.require_admin(request)
    return {"users": [store.public_user(u) for u in store.list_users()]}


@router.post("/api/auth/users", status_code=201)
async def create_user(body: UserCreate, request: Request):
    auth.require_admin(request)
    try:
        user = store.create_user(body.email, body.password, body.name, body.role)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": store.public_user(user)}


@router.patch("/api/auth/users/{user_id}")
async def patch_user(user_id: str, body: UserPatch, request: Request):
    """Change someone's name, role, password or whether they can sign in.

    A new role or password, or being switched off, ends every session they
    have. An admin may give up their own admin role while another admin is
    left, but not switch themselves off, and changes their own password
    with POST /api/auth/password, which asks for the current one."""
    admin = auth.require_admin(request)
    target = store.get_user(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="No such account.")
    patch = body.model_dump(exclude_unset=True, exclude_none=True)
    if not patch:
        raise HTTPException(status_code=400, detail="Nothing to change.")
    if user_id == admin.get("id"):
        if "password" in patch:
            raise HTTPException(status_code=400, detail="Change your own password "
                                "under Sign-in, with your current one.")
        if patch.get("disabled") and store.last_active_admin_id(except_id=user_id):
            raise HTTPException(status_code=400, detail="You cannot switch off your own account.")
    try:
        user = store.update_user(user_id, patch)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="No such account.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if patch.get("disabled") or "password" in patch or user["role"] != target["role"]:
        sessions.destroy_user_sessions(user_id)
    return {"user": store.public_user(user)}


@router.delete("/api/auth/users/{user_id}")
async def delete_user(user_id: str, request: Request, later: BackgroundTasks):
    admin = auth.require_admin(request)
    target = store.get_user(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="No such account.")
    if user_id == admin.get("id"):
        raise HTTPException(status_code=400, detail="You cannot delete your own account.")
    try:
        store.delete_user(user_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="No such account.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    sessions.destroy_user_sessions(user_id)
    later.add_task(leaving.clean_up, user_id)  # ntfy may be slow to answer
    return {"ok": True}


# --- the shared Blink session --------------------------------------------------------


@router.get("/api/account/status")
async def account_status(request: Request):
    auth.require_user(request)
    session = getattr(request.app.state, "session", None)
    return blink_status.status(session)


@router.post("/api/account/relogin")
async def account_relogin(body: ReloginBody, request: Request):
    # A fresh relogin (no OTP) drops the cached token and starts a new
    # sign-in from the .env credentials or the ones typed in, the same
    # rate-limit-consuming action /api/login reserves for admins. An OTP against a pending
    # relogin is only a continuation of a sign-in an admin started, so
    # like /api/login it is open to any signed-in user.
    typed = bool(body.email or body.password)
    if body.otp and not typed and not body.new_code:
        auth.require_user(request)
    else:
        auth.require_admin(request)
    details = ((body.email or "").strip(), body.password or "") if typed else None
    if details and not all(details):
        raise HTTPException(status_code=400, detail="Type both the email and the password.")
    session = getattr(request.app.state, "session", None)
    try:
        result = await blink_status.relogin(
            session, otp=None if typed or body.new_code else body.otp,
            details=details, new_code=body.new_code)
    except blink_status.DetailsNeeded as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    status = result["status"]
    if not result["ok"] and status.get("otp_required"):
        raise HTTPException(
            status_code=401,
            detail="Blink asked for a one-time code. Send it with POST /api/login.",
        )
    if not result["ok"]:
        raise HTTPException(status_code=502, detail=status.get("error") or "Re-login failed.")
    # The clip worker and the recording scheduler read the session from
    # app.state.blink on every pass; a sign-in completed here (the UI
    # submits the one-time code through this route) must update it, or
    # they keep seeing None and never index clips.
    request.app.state.blink = getattr(session, "blink", None)
    return result


# --- global app settings ------------------------------------------------------------------


@router.get("/api/settings")
async def get_settings(request: Request):
    auth.require_user(request)
    return settings_store.get_settings()


@router.put("/api/settings")
async def put_settings(request: Request):
    auth.require_admin(request)
    try:
        patch = await request.json()
    except Exception as exc:  # noqa: BLE001 - bad JSON is a 400, not a 500
        raise HTTPException(status_code=400, detail="Body must be a JSON object.") from exc
    try:
        return settings_store.update_settings(patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc