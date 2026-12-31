"""Status and re-login for the shared Blink session.

The app keeps one Blink session (blink_client.py). This module reports
its state without exposing the account email in full, and handles the
two things that go wrong in daily use:

- the token cache goes stale or Blink revokes it, so the session drops
  to logged_out or error and needs a re-login;
- the credentials in .env change (password reset at Blink), and every
  login then fails with "Invalid email or password". The status says so
  plainly instead of retrying forever.

Re-login is rate limited (settings_store relogin_backoff_seconds) so a
wrong password cannot hammer Blink into a lockout. No blinkpy import
here: the session object comes from the app and is only used through
its login()/state interface, which keeps this module testable.
"""

import logging
import os
import time
from typing import Any

from . import settings_store

log = logging.getLogger("account.blink_status")

# Last re-login attempt (module-level: one Blink session per process).
_last_attempt_at: float | None = None


def mask_email(email: str | None, mask: bool = True) -> str | None:
    """sam.taylor@example.com -> sa***@example.com. None stays None."""
    if not email:
        return None
    if not mask:
        return email
    if "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    keep = local[:2] if len(local) >= 2 else local[:1]
    return f"{keep}***@{domain}"


def status(session: Any | None) -> dict[str, Any]:
    """The Blink account status for GET /api/account/status."""
    settings = settings_store.get_settings()
    if session is None:
        return {"available": False}

    state = getattr(session, "state", "logged_out")
    error = getattr(session, "error", None)
    email = getattr(session, "email", None) or os.environ.get("BLINK_EMAIL", "")
    credentials_rejected = (
        bool(getattr(session, "credentials_rejected", False))
        or (bool(error) and "invalid" in str(error).lower())
    )

    relogin_in = _relogin_wait(session)
    cooldown = getattr(session, "cooldown_remaining", None)
    if callable(cooldown):
        relogin_in = max(relogin_in, cooldown())
    # Whether a sign-in flow is actually waiting for the code right now.
    # The pending flow lives in memory, so it is gone after a restart;
    # the UI uses this to tell "enter the code below" from "the code
    # request expired, sign in again".
    pending = getattr(session, "pending_otp", None)
    if not isinstance(pending, bool):
        pending = getattr(session, "state", None) == "needs_otp" and getattr(
            session, "_pending", None
        ) is not None
    return {
        "available": True,
        "state": state,
        "logged_in": state == "logged_in",
        "otp_required": state == "needs_otp",
        "pending_otp": bool(pending),
        "email": mask_email(email, settings["mask_email"]),
        "error": error,
        # Blink said the credentials themselves were refused: retrying
        # with the same .env values cannot help, the admin must update
        # BLINK_EMAIL / BLINK_PASSWORD and restart.
        "credentials_rejected": credentials_rejected,
        "relogin_available_in_s": relogin_in,
    }


def _relogin_wait(session: Any | None = None) -> int:
    settings = settings_store.get_settings()
    backoff = settings["relogin_backoff_seconds"]
    # A credentials-rejected or rate-limited failure gets Blink's own
    # cooldown window, so button presses cannot renew the rate limit.
    if getattr(session, "credentials_rejected", False) or getattr(
        session, "rate_limited", False
    ):
        from ..blink_client import COOLDOWN_SECONDS

        backoff = max(backoff, COOLDOWN_SECONDS)
    if _last_attempt_at is None or backoff <= 0:
        return 0
    return max(0, int(backoff - (time.time() - _last_attempt_at)) + 1)


async def relogin(session: Any | None, otp: str | None = None) -> dict[str, Any]:
    """Drop the cached tokens and log in to Blink again.

    Returns a dict with "ok" plus the fresh status. Raises ValueError
    when the backoff has not passed yet. Never raises for a Blink
    failure: the reason comes back in the status.
    """
    global _last_attempt_at
    if session is None:
        raise ValueError("No Blink session.")
    # A one-time code against a pending sign-in is a continuation, not
    # a new sign-in: the backoff and the persisted cooldown must not
    # block it, and it must not stamp the attempt timer. A wrong code
    # is not a credential/rate-limit failure either.
    pending = getattr(session, "pending_otp", None)
    if not isinstance(pending, bool):
        pending = getattr(session, "state", None) == "needs_otp" and getattr(session, "_pending", None) is not None
    is_otp_continuation = bool(otp) and pending
    if not is_otp_continuation:
        wait = _relogin_wait(session)
        if wait:
            raise ValueError(f"Re-login was tried recently. Try again in {wait}s.")

        # Respect the persisted sign-in pause too, so pressing the button
        # cannot renew Blink's rate limit while credentials are unchanged.
        cooldown = getattr(session, "cooldown_remaining", None)
        if callable(cooldown) and cooldown():
            raise ValueError(
                f"Blink sign-in is paused after a failed attempt. "
                f"Try again in {cooldown()}s, or change the credentials in .env."
            )

        # A stale or revoked token cache is the usual reason to re-login,
        # so remove it first and let login() start from the credentials.
        # Only a fresh sign-in does this; a pending flow keeps its state.
        token_path = getattr(session, "token_path", None) or os.path.join(
            os.environ.get("DATA_DIR", "/data"), "blink_tokens.json"
        )
        try:
            if os.path.exists(token_path):
                os.remove(token_path)
                log.info("removed the cached Blink tokens before re-login")
        except OSError as exc:
            log.warning("token cache not removed: %s", exc)

    try:
        await session.login(otp=otp)
    except Exception as exc:  # noqa: BLE001 - any blinkpy failure is status, not a 500
        log.exception("re-login raised %s", exc)
        session.state = "error"
        session.error = f"Re-login failed: {exc}"
    finally:
        # Stamp the backoff for a fresh sign-in attempt only. OTP
        # continuations (and a fresh attempt that lands on a pending
        # code) never stamp it, so entering a code cannot renew the
        # pause; credential/rate-limit failures still do.
        if not is_otp_continuation and getattr(session, "state", None) != "needs_otp":
            _last_attempt_at = time.time()

    return {"ok": getattr(session, "state", "") == "logged_in", "status": status(session)}


def note_attempt() -> None:
    """Tests: reset the backoff timer."""
    global _last_attempt_at
    _last_attempt_at = None