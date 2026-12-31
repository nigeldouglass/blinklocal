"""One shared Blink session for the app.

Wraps blinkpy: the cached token file, the OAuth v2 login and the
one-time-code step. The app keeps a single session; the endpoints
read from it.

Blink rate-limits repeated sign-in failures (a roughly 10 minute
cooldown per account). To avoid renewing that cooldown, a failed
login is recorded in data/blink_login.json, the startup login is
skipped while that record is fresh, and the error says which kind of
failure it was (credentials refused, rate limited, or unknown).
"""

import hashlib
import json
import logging
import os
import time

from typing import Any

import aiohttp
from blinkpy.auth import Auth, BlinkTwoFARequiredError
from blinkpy.blinkpy import Blink
from blinkpy.helpers import util

from . import blinkloop, config

log = logging.getLogger("blink_client")

# How long a failed sign-in pauses new attempts, matching Blink's own
# rate-limit window.
COOLDOWN_SECONDS = 600

# A pending one-time-code flow lives in memory, so a restart loses it
# and the next startup sign-in would make Blink send a fresh code.
# Restart loops therefore turn into an SMS spam. The startup sign-in
# skips while a pending attempt is this recent; an explicit "Sign in
# again" is not blocked.
PENDING_GUARD_SECONDS = 600


def _login_record_file() -> str:
    return os.path.join(config.DATA_DIR, "blink_login.json")


def _fingerprint(details: tuple[str, str] | None = None) -> str:
    """Identifies the sign-in details, those in .env unless others are
    given; a change clears the pause."""
    raw = "\n".join(details or (config.BLINK_EMAIL, config.BLINK_PASSWORD))
    return hashlib.sha256(raw.encode()).hexdigest()


class _StatusCatcher(logging.Handler):
    """Watches blinkpy's log lines during a login to classify failures.

    blinkpy logs "OAuth signin failed: status=NNN" without raising, so
    this is how the session learns whether Blink refused the
    credentials (401/403) or rate-limited the attempts (429).
    """

    def __init__(self) -> None:
        super().__init__()
        self.status_code: int | None = None
        self.rate_limited = False

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if "status=" in msg and "failed" in msg.lower():
            try:
                self.status_code = int(msg.split("status=", 1)[1].split()[0])
            except (ValueError, IndexError):
                pass
        if self.status_code == 429:
            self.rate_limited = True


async def _save_tokens(blink) -> None:
    """Write the token file, readable only by its owner. blinkpy makes a
    new file private but leaves an existing one as it was."""
    if os.path.exists(config.TOKEN_FILE):
        os.chmod(config.TOKEN_FILE, 0o600)
    await blink.save(config.TOKEN_FILE)


class BlinkSession:
    """Holds the single Blink session and its state.

    state is one of: logged_out, needs_otp, logged_in, error.
    """

    def __init__(self) -> None:
        self.blink: Blink | None = None
        self._pending: Blink | None = None
        self.state = "logged_out"
        self.error: str | None = None
        self.credentials_rejected = False
        self.rate_limited = False
        # The last sign-in never got as far as Blink: no internet, say.
        self.unreachable = False
        # An email and password typed into the app. In memory only, and only
        # until Blink has answered; never written down or logged.
        self._typed: tuple[str, str] | None = None

    @property
    def has_saved_details(self) -> bool:
        """True when .env holds an email and password to sign in with."""
        return bool(config.BLINK_EMAIL and config.BLINK_PASSWORD)

    @property
    def email(self) -> str:
        """The account's email address, as far as it is known."""
        if self._typed:
            return self._typed[0]
        auth = getattr(self.blink, "auth", None)
        data = getattr(auth, "data", None) or {}
        return data.get("username") or config.BLINK_EMAIL

    # -- failure record: keeps restarts from renewing Blink's cooldown --

    def _record_failure(self, rejected: bool = False, rate_limited: bool = False) -> None:
        try:
            with open(_login_record_file(), "w", encoding="utf-8") as fh:
                json.dump(
                    {"ts": time.time(), "fp": _fingerprint(self._typed),
                     "rejected": rejected, "rate_limited": rate_limited,
                     "outcome": "failed"},
                    fh,
                )
        except OSError:
            log.warning("could not write the login failure record")

    def _record_pending(self) -> None:
        """Record that a sign-in is waiting for a one-time code.

        Survives a restart (in data/, not memory) so the startup login
        knows Blink already sent a code minutes ago and would send
        another one if it tried again right away.
        """
        try:
            with open(_login_record_file(), "w", encoding="utf-8") as fh:
                json.dump(
                    {"ts": time.time(), "fp": _fingerprint(self._typed),
                     "outcome": "pending"},
                    fh,
                )
        except OSError:
            log.warning("could not write the pending sign-in record")

    def _clear_failure(self) -> None:
        try:
            os.remove(_login_record_file())
        except OSError:
            pass

    def _skip_for_cooldown(self) -> bool:
        """True when a recent failed attempt with the same credentials
        is still inside the cooldown window, or when a pending
        one-time-code attempt is recent enough that restarting again
        would only make Blink send another code."""
        try:
            with open(_login_record_file(), encoding="utf-8") as fh:
                rec = json.load(fh)
        except (OSError, ValueError):
            return False
        if rec.get("fp") != _fingerprint():
            return False  # the credentials changed: try again
        age = time.time() - float(rec.get("ts") or 0)
        if rec.get("rejected") or rec.get("rate_limited"):
            if age >= COOLDOWN_SECONDS:
                return False
            self.state = "error"
            self.credentials_rejected = bool(rec.get("rejected"))
            self.rate_limited = bool(rec.get("rate_limited"))
            mins = max(1, int((COOLDOWN_SECONDS - age) / 60) + 1)
            self.error = (
                "Sign-in paused to respect Blink's rate limit: the last "
                f"attempt failed about {int(age / 60)} minute(s) ago. It "
                f"retries automatically in about {mins} minute(s), or as "
                "soon as the credentials in .env change."
            )
            return True
        if rec.get("outcome") == "pending" and age < PENDING_GUARD_SECONDS:
            self.state = "logged_out"
            mins = max(1, int((PENDING_GUARD_SECONDS - age) / 60) + 1)
            self.error = (
                "Skipped the automatic sign-in on start-up: a sign-in "
                f"waiting for a one-time code started about {int(age / 60)} "
                "minute(s) ago, and its code cannot survive a restart. "
                f"Trying again now would send a new code, so this waits "
                f"{mins} minute(s) instead. Use Sign in again for a "
                "fresh code now."
            )
            return True
        return False

    @property
    def pending_otp(self) -> bool:
        """True while a sign-in is waiting for a one-time code."""
        return self.state == "needs_otp" and self._pending is not None

    def cooldown_remaining(self, details: tuple[str, str] | None = None) -> int:
        """Seconds left of the persisted sign-in pause for these details
        (those in .env unless others are given), or 0. Gates manual
        re-login attempts too."""
        try:
            with open(_login_record_file(), encoding="utf-8") as fh:
                rec = json.load(fh)
        except (OSError, ValueError):
            return 0
        if not rec.get("rejected") and not rec.get("rate_limited"):
            return 0
        # Blink's limit on attempts is not lifted by typing something else.
        if rec.get("fp") != _fingerprint(details) and not (
                details and rec.get("rate_limited")):
            return 0
        return max(0, int(COOLDOWN_SECONDS - (time.time() - float(rec.get("ts") or 0))) + 1)

    async def _complete_pending(self, pending, otp: str) -> bool:
        """Verify a one-time code against the pending sign-in.

        A wrong code is not a credential or rate-limit failure: it
        keeps the pending flow, leaves the persisted cooldown record
        untouched, and does not stamp any attempt time, so entering
        the correct code during a pause still works.
        """
        ok = await pending.auth.complete_2fa_login(otp)
        if not ok:
            self.state = "needs_otp"
            self.error = (
                "Blink rejected the one-time code. Check the code "
                "and try again; it stays valid until it expires."
            )
            return False
        self._pending = None
        self._typed = None
        ok = await pending.start()
        if not ok:
            self.blink = None
            self.state = "error"
            self.error = (
                "Blink accepted the code but sign-in did not finish. "
                "Press \"Sign in again\" to try again."
            )
            return False
        self.blink = pending
        self.state = "logged_in"
        self.error = None
        self.credentials_rejected = False
        self.rate_limited = False
        self._clear_failure()
        try:
            await _save_tokens(pending)
        except Exception:  # noqa: BLE001 - a failed cache must not break login
            log.exception("could not cache the login tokens")
        log.info("logged in, %d camera(s)", len(pending.cameras))
        return True

    async def login(self, otp: str | None = None, startup: bool = False,
                    details: tuple[str, str] | None = None,
                    new_code: bool = False) -> bool:
        """Log in to Blink. True when the session is usable.

        All blinkpy work runs on the one background loop (blinkloop):
        blinkpy's aiohttp session is bound to the loop it was created
        on, and every later blinkpy call (refresh, manifest,
        downloads) must run there too. Called from the FastAPI main
        loop or a worker thread, this submits the sign-in to the blink
        loop and awaits the result without blocking.

        startup=True is the boot-time call: it is skipped while a failed
        attempt with the same .env credentials is inside the cooldown,
        so restarting the server cannot renew Blink's rate limit.

        Uses the cached token file when present. On a first login Blink
        may email a one-time code; pass it as otp. Without it the state
        becomes needs_otp and POST /api/login can complete the login.

        details is an email and password typed into the app, used instead
        of those in .env. new_code gives up on the code Blink sent and
        starts again, so that it sends another.
        """
        if details or new_code:
            self._pending = None
            self._typed = details or self._typed
        try:
            return await blinkloop.run_async(self._login_impl(otp, startup))
        finally:
            if self.state != "needs_otp":
                self._typed = None

    async def _login_impl(self, otp: str | None = None, startup: bool = False) -> bool:
        otp = otp or os.environ.get("BLINK_OTP") or None

        # A one-time-code submission against a pending flow is a
        # continuation, not a new sign-in: it must not be blocked by
        # (or re-arm) the cooldown, and it must reuse the pending
        # auth object -- the CSRF/PKCE state Blink issued with the
        # code lives there, and a fresh flow would invalidate it.
        if otp and self._pending is not None:
            pending = self._pending
            return await self._complete_pending(pending, otp)
        if otp:
            # A code with no pending flow cannot be checked against
            # anything Blink issued. Do not start a fresh sign-in for
            # it and do not record a failure: the caller needs to
            # start a sign-in first (admin only) to create a pending.
            self.state = "needs_otp"
            self.error = (
                "No pending sign-in is waiting for a one-time code. "
                "Start sign-in first, then enter the code Blink sends."
            )
            return False
        if self._pending is not None:
            # Still waiting for the code: report that without
            # discarding the pending flow or starting a new sign-in.
            self.state = "needs_otp"
            return False

        if startup and self._skip_for_cooldown():
            log.info("startup login skipped: %s", self.error)
            return False

        self.unreachable = False
        blink = None
        if blink is None:
            self._pending = None
            blink = Blink()
            typed = self._typed
            if typed:
                self.credentials_rejected = self.rate_limited = False
                blink.auth = Auth(
                    login_data={"username": typed[0], "password": typed[1]},
                    no_prompt=True, save_password=False)
            elif os.path.exists(config.TOKEN_FILE):
                login_data = await util.json_load(config.TOKEN_FILE)
                if login_data:
                    # The password is not kept in the token file. blinkpy
                    # needs it only when the saved sign-in has expired.
                    if (config.BLINK_PASSWORD and login_data.get("username")
                            in (None, "", config.BLINK_EMAIL)):
                        login_data["username"] = config.BLINK_EMAIL
                        login_data["password"] = config.BLINK_PASSWORD
                    blink.auth = Auth(login_data=login_data, no_prompt=True,
                                      save_password=False)
                    log.info("using cached Blink tokens")
            elif config.BLINK_EMAIL and config.BLINK_PASSWORD:
                blink.auth = Auth(
                    login_data={
                        "username": config.BLINK_EMAIL,
                        "password": config.BLINK_PASSWORD,
                    },
                    no_prompt=True,
                    save_password=False,
                )
            else:
                self.state = "error"
                self.error = "This server has not been signed in to Blink yet."
                return False

        catcher = _StatusCatcher()
        for name in ("blinkpy.api", "blinkpy.auth", "blinkpy.blinkpy"):
            logging.getLogger(name).addHandler(catcher)
        try:
            ok = await blink.start()
        except BlinkTwoFARequiredError:
            self._pending = blink
            self.state = "needs_otp"
            self._record_pending()
            self.error = (
                "Blink sent a one-time code (SMS or app push to the "
                "phone on the Blink account). Wait a minute for it, "
                "then enter it below."
            )
            log.info("one-time code required")
            return False
        except (aiohttp.ClientConnectionError, TimeoutError, OSError) as exc:
            # Not recorded as a failure: Blink never saw it, so there is no
            # limit to respect.
            log.warning("Blink can't be reached: %s", exc)
            self.state, self.blink, self.unreachable = "error", None, True
            self.error = ("Blink can't be reached. Check this server's internet "
                          "connection" + (", then try again." if self._typed else
                                          ". The app tries again every minute."))
            session = getattr(blink.auth, "session", None)
            if session is not None:
                await session.close()
            return False
        finally:
            for name in ("blinkpy.api", "blinkpy.auth", "blinkpy.blinkpy"):
                logging.getLogger(name).removeHandler(catcher)

        if not ok:
            self.state = "error"
            self.blink = None
            if catcher.rate_limited or catcher.status_code == 429:
                self.rate_limited = True
                self.error = (
                    "Blink is rate-limiting sign-in attempts for this "
                    "account (usually about 10 minutes). Wait for the "
                    "cooldown, then use Sign in again."
                )
                self._record_failure(rate_limited=True)
            elif catcher.status_code in (401, 403):
                self.credentials_rejected = True
                self.error = (
                    "Blink refused the email or password. Check them and "
                    "try again."
                ) if self._typed else (
                    "Blink refused the sign-in: invalid email or "
                    "password. Check the Blink app account (More > "
                    "Settings) and update BLINK_EMAIL / BLINK_PASSWORD "
                    "in .env, then restart the server."
                )
                self._record_failure(rejected=True)
            else:
                self.error = (
                    "Blink sign-in failed. See the server log for the "
                    "blinkpy error (docker logs blinklocal)."
                )
                self._record_failure()
            return False

        self.blink = blink
        self._pending = None
        self.state = "logged_in"
        self.error = None
        self.credentials_rejected = False
        self.rate_limited = False
        self._clear_failure()
        try:
            await _save_tokens(blink)
        except Exception:  # noqa: BLE001 - a failed cache must not break login
            log.exception("could not cache the login tokens")
        log.info("logged in, %d camera(s)", len(blink.cameras))
        return True

    def camera_list(self) -> list[dict]:
        """Cameras with their sync module and status, for the API."""
        if self.state != "logged_in" or self.blink is None:
            return []
        cameras = []
        for cam in self.blink.cameras.values():
            sync = cam.sync
            cameras.append(
                {
                    # Some account names carry stray spaces; clips store
                    # them trimmed, so trim here too or they never match.
                    "name": str(cam.name or "").strip(),
                    # Real BlinkCamera attributes in blinkpy. The
                    # streaming module reads camera_id from this dict.
                    "camera_id": cam.camera_id,
                    "sync_module": sync.name,
                    "camera_type": cam.camera_type,
                    "online": cam.online,
                    "battery": cam.battery,
                    "temperature_c": cam.temperature_c,
                    "motion_detected": cam.motion_detected,
                    "local_storage_active": sync.local_storage,
                    "local_storage_used_pct": sync.local_storage_used,
                    "local_storage_full": sync.local_storage_full,
                }
            )
        return cameras

    def system_status(self) -> dict[str, Any]:
        """The full status the UI's Home and Devices views read.

        The frontend expects {name, camera_count, cameras, sync_module,
        logged_in, online} plus the login state, not just the state
        string: Home counted cameras from this endpoint, so a bare
        {state, error} showed "0 cameras" while /api/cameras was fine.
        """
        logged_in = self.state == "logged_in" and self.blink is not None
        if not logged_in:
            return {
                "state": self.state,
                "error": self.error,
                "pending_otp": self.pending_otp,
                "logged_in": False,
                "online": False,
                "name": None,
                "camera_count": 0,
                "cameras": [],
                "sync_module": None,
            }
        cams = self.camera_list()
        syncs = list(getattr(self.blink, "sync", {}).values())
        sm = None
        if syncs:
            from .health.facts import sync_online  # imports this module's users
            from .usbdrive import store as usb_drive
            primary = syncs[0]
            ejected = usb_drive.get(getattr(primary, "sync_id", None))
            sm = {
                "name": getattr(primary, "name", None),
                # blinkpy calls it version; the UI reads firmware/version.
                "firmware": getattr(primary, "version", None),
                "version": getattr(primary, "version", None),
                # blinkpy's own "online" is only read at sign-in.
                "online": sync_online(self.blink, primary) is True,
                "status": getattr(primary, "status", None),
                # Percentage when the sync module reports one, else null.
                "local_storage_used": getattr(
                    primary, "local_storage_used", None
                ),
                # The last figures are from before it was ejected.
                "local_storage_full": not ejected and bool(
                    getattr(primary, "local_storage_full", False)
                ),
                # "waiting": asked for, but Blink doesn't show it yet.
                "drive_ejected": ("yes" if ejected["seen_off"] else "waiting")
                if ejected else None,
            }
        return {
            "state": self.state,
            "error": self.error,
            "pending_otp": self.pending_otp,
            "logged_in": True,
            "online": bool(sm["online"]) if sm else True,
            "name": (sm or {}).get("name") or "Sync module",
            "camera_count": len(cams),
            "cameras": cams,
            "sync_module": sm,
        }


# The one session for the whole app. main.py drives the login lifecycle;
# the feature modules (streaming endpoints, clip worker, notification
# poller) read this same instance.
session = BlinkSession()