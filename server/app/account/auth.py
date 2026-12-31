"""Sign-in flow, the auth gate middleware and the request helpers.

Login is email + password against the store in store.py, with a per-IP
rate limit so a wrong password cannot be guessed from the LAN. A valid
login sets the blink_session cookie (sessions.py). The gate middleware
protects /api routes by default (enforce_auth defaults on); before any
user exists nothing is enforced, so a fresh install is never locked out.

Wiring one-liner: register_account(app) from the package __init__.
"""

import ipaddress
import logging
import os
import threading
import time
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from . import sessions, settings_store, store

log = logging.getLogger("account.auth")

# Paths the gate never blocks: the health check and the sign-in itself.
# /api/auth/me is not exempt; it answers {authenticated: false} without
# blocking, which the UI uses to decide whether to show the sign-in form.
# /api/auth/me is exempt so the UI can learn gate_active and show the
# sign-in form instead of a bare 401; it never leaks user data when
# unauthenticated (it returns {"authenticated": false}).
GATE_EXEMPT = {"/api/health", "/api/auth/login", "/api/auth/me"}

_attempt_lock = threading.Lock()
# ip -> [failed_count, first_failure_ts]
_attempts: dict[str, list] = {}


# --- bootstrap ---------------------------------------------------------------


def bootstrap_from_env() -> dict[str, Any] | None:
    """Create the first admin account from ADMIN_EMAIL / ADMIN_PASSWORD.

    Creates the account when no users exist yet, so it never touches
    accounts the admin has since created. Returns the new user or None.

    If the admin already exists but has never logged in (a failed first
    setup, e.g. a typo'd password or email in .env), its password is
    re-synced from .env here, so the corrected .env actually works after
    a restart. Once the account has logged in, the .env password is
    never applied again: a password the admin set in the app wins.
    """
    email = os.environ.get("ADMIN_EMAIL", "").strip()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not email or not password:
        return None
    # list_users takes the store lock itself; do not hold it here too, or
    # the non-reentrant lock deadlocks. create_user re-checks for a
    # duplicate under the lock, so a rare double bootstrap is harmless.
    users = store.list_users()
    if not users:
        try:
            user = store.create_user(email, password, name="Admin", role="admin")
        except ValueError as exc:
            log.warning("admin bootstrap failed: %s", exc)
            return None
        log.info("admin account bootstrapped from environment (%s)", user["email"])
        return user

    # Existing install: repair the .env admin only while it is untouched.
    email_l = email.strip().lower()
    for u in users:
        if (u.get("role") == "admin" and not u.get("disabled")
                and (u.get("email") or "").lower() == email_l
                and not u.get("last_login_at")):
            if store.verify_password(password, u.get("password") or {}):
                return None  # already in sync; nothing to do
            try:
                user = store.update_user(u["id"], {"password": password})
            except (KeyError, ValueError) as exc:
                log.warning("admin password sync failed: %s", exc)
                return None
            log.info("admin password re-synced from environment (%s): the "
                     "stored one was set by an earlier setup and this "
                     "account has never logged in", user["email"])
            return user
    return None


# --- login rate limiting -------------------------------------------------------


def trusted_proxy_enabled() -> bool:
    """Whether X-Forwarded-For may be trusted for login lockout keys.

    Only when the app sits behind a trusted reverse proxy that sets
    the header and clients cannot supply it directly. Enabled by the
    TRUST_PROXY=1 environment variable or the trusted_proxy app
    setting (either one). Off by default: the socket peer is used.
    """
    if os.environ.get("TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    try:
        return bool(settings_store.get_settings().get("trusted_proxy"))
    except Exception:  # noqa: BLE001 - never let a settings read break login
        return False


def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if not trusted_proxy_enabled():
        return peer
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        candidate = forwarded.split(",")[0].strip()
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass  # malformed header: fall back to the socket peer
    return peer


def check_not_locked_out(ip: str) -> None:
    """Raise ValueError with seconds remaining when this IP is locked out."""
    settings = settings_store.get_settings()
    window = settings["login_lockout_minutes"] * 60
    with _attempt_lock:
        entry = _attempts.get(ip)
        if not entry:
            return
        count, first = entry
        if count < settings["login_max_attempts"]:
            return
        remaining = window - (time.time() - first)
        if remaining <= 0:
            _attempts.pop(ip, None)
            return
        raise ValueError(f"Too many failed sign-ins. Try again in {int(remaining) + 1}s.")


def record_failed_attempt(ip: str) -> None:
    settings = settings_store.get_settings()
    window = settings["login_lockout_minutes"] * 60
    with _attempt_lock:
        entry = _attempts.get(ip)
        now = time.time()
        if entry and now - entry[1] > window:
            entry = None
        if entry:
            entry[0] += 1
        else:
            _attempts[ip] = [1, now]


def clear_attempts(ip: str) -> None:
    with _attempt_lock:
        _attempts.pop(ip, None)


def reset_attempts() -> None:
    """Tests only."""
    with _attempt_lock:
        _attempts.clear()


# --- the login itself ------------------------------------------------------------


def login(email: str, password: str, request: Request) -> tuple[dict[str, Any], str]:
    """Verify credentials and open a session. Returns (public_user, token).

    Raises ValueError with a user-safe message on any failure. The same
    message for unknown email and wrong password, so the endpoint does
    not reveal which accounts exist.
    """
    ip = _client_ip(request)
    check_not_locked_out(ip)

    user = store.get_user_by_email(email or "")
    ok = False
    if user is not None:
        # Hash even when the user is missing or disabled, so a wrong
        # password takes the same time either way.
        ok = store.verify_password(password or "", user["password"])
    else:
        store.verify_password(password or "", store.hash_password("timing-equaliser"))

    if user is None or not ok:
        record_failed_attempt(ip)
        raise ValueError("Email or password is not correct.")
    if user.get("disabled"):
        raise ValueError("This account has been disabled. Ask the admin to re-enable it.")

    clear_attempts(ip)
    store.touch_last_login(user["id"])
    settings = settings_store.get_settings()
    token = sessions.create_session(user["id"], settings["session_days"])
    # The password may have been changed, or the account removed, while this
    # one was being checked. Sessions made before that were ended; end this too.
    now = store.get_user(user["id"])
    if now is None or now.get("disabled") or now["password"] != user["password"]:
        sessions.destroy_session(token)
        raise ValueError("Email or password is not correct.")
    return store.public_user(now), token


# --- request helpers --------------------------------------------------------------


def gate_active() -> bool:
    """True when /api routes need a signed-in user.

    Fail closed: enforce_auth defaults on, so the gate engages as soon
    as the first user exists. The only open state is a fresh install
    with no users at all, which has nothing to protect yet.
    """
    settings = settings_store.get_settings()
    if not settings["enforce_auth"]:
        return False
    return len(store.list_users()) > 0


def current_user(request: Request) -> dict[str, Any] | None:
    """The signed-in user for a request, or None.

    Resolves the cookie whenever it is present and valid, whether or not
    the gate is enforced, so /api/auth/me and the password endpoint work
    during setup as well as afterwards. Enforcement (401 on refusal) is
    the gate's job, decided separately in require_user and the middleware.
    """
    token = request.cookies.get(sessions.COOKIE_NAME, "")
    if not token:
        return None
    record = sessions.resolve(token)
    if record is None:
        return None
    user = store.get_user(record["user_id"])
    if user is None or user.get("disabled"):
        return None
    return user


def require_user(request: Request) -> dict[str, Any]:
    """The signed-in user, or 401 when no session and users exist.

    Fail closed once any user exists, even when the general gate is
    switched off; only a fresh install with no users returns {}.
    """
    user = current_user(request)
    if user is not None:
        return user
    if len(store.list_users()) == 0:
        return {}
    raise HTTPException(status_code=401, detail="Not signed in.")


def require_admin(request: Request) -> dict[str, Any]:
    """Require a signed-in admin, regardless of the enforce_auth gate.

    Independent of gate_active() by design: turning the gate off must
    never make admin endpoints open to anonymous or non-admin callers.
    """
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Not signed in.")
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required.")
    return user


# --- the gate middleware -------------------------------------------------------------


class AuthGateMiddleware(BaseHTTPMiddleware):
    """401 on /api routes when enforce_auth is on and no user is signed in.

    Only /api is gated: the UI itself is a static single-page app on the
    LAN and shows the sign-in form when /api/auth/me says unauthenticated.
    """

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (
            request.method != "OPTIONS"
            and path.startswith("/api/")
            and path not in GATE_EXEMPT
            and gate_active()
            and current_user(request) is None
        ):
            return JSONResponse(
                status_code=401,
                content={"detail": "Not signed in.", "login_required": True},
            )
        return await call_next(request)