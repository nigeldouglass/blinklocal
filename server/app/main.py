"""FastAPI app.

The integration point. Everything built so far is wired here:

- the shared Blink session (blink_client.py);
- accounts: register_account(app) mounts /api/auth, /api/account
  and /api/settings, adds the auth-gate middleware and bootstraps the first
  admin from ADMIN_EMAIL/ADMIN_PASSWORD;
- the clip library: register_clips(app) mounts /api/clips and
  starts the download worker;
- clip recording and cache: register_recording(app) starts the
  scheduler and mounts /api/recording;
- live view: register_liveview(app) mounts /api/live;
- the web UI: static files from app/static/;
- notifications: the /api/notifications router and the poller.

Auth is fail-closed: once any app user exists, /api routes need a signed-in user and Blink sign-in/out is admin-only (see account/auth.py).
"""

import asyncio
import functools
import hashlib
import logging
import os
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import DATA_DIR
from .restore import apply as restore_apply

# First, while nothing has read the data folder yet.
restore_apply.run(DATA_DIR)

from .account import auth as account_auth  # noqa: E402
from .account import register_account
from .ai import router as ai_router, service as ai_service
from .ai import set_clip_store as ai_set_clip_store
from .arming import register as register_arming
from .blink_client import session
from .clips import register_clips
from .clips import services as clip_services
from .config import TOKEN_FILE
from .health import register_health, register_listener
from .highlights import register as register_highlights
from .camthumbs import register as register_camthumbs
from .diary import router as diary_router
from .wasted import router as wasted_router
from .backup import router as backup_router
from .restore.router import router as restore_router
from .autobackup.router import register as register_autobackup
from . import applehome
from . import homeassistant
from .liveview import register as register_liveview
from .notifications import api as notifications_api
from .notifications import channels as alert_channels
from .notifications import poller as notifications_poller
from .photos import register_photos
from .recording import register_recording
from .blinksettings import register as register_blinksettings
from .usbdrive import register as register_usbdrive
from . import tls

log = logging.getLogger("blinklocal")

APP_DIR = Path(__file__).resolve().parent


async def _until_blink_answers(app: FastAPI, wait: float = 60) -> None:
    """The app starts without the internet; this signs in once it is back."""
    while session.unreachable:
        await asyncio.sleep(wait)
        if session.unreachable:     # nobody pressed Sign in meanwhile
            try:
                await session.login(startup=True)
            except Exception:  # noqa: BLE001 - try again next time
                log.exception("signing in to Blink failed")
            app.state.blink = session.blink


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO)
    await session.login(startup=True)

    # Feature modules read the session from app.state: the clip worker
    # wants the raw blinkpy session (None until login), the poller the
    # wrapper. Both are updated again after a login with a code.
    app.state.session = session
    app.state.blink = session.blink

    clip_store = register_clips(app)
    register_recording(app)
    # A+ live view (Blink's own live-view websocket, one session at a
    # time, optional recording into the clip library). Needs the clip
    # store: a live recording is saved through it.
    register_liveview(app, clip_store)
    register_camthumbs(app, clip_store, getattr(app.state, "liveview", None))
    register_photos(app, clip_store, getattr(app.state, "liveview", None))
    app.include_router(ai_router)
    # Hand the AI backfill the live clip store. Its download queue must
    # land in the same store the download worker polls; without this the
    # backfill fell back to writing clips_index.json behind the worker's
    # in-memory copy, and the 5-minute re-index overwrote it, so no
    # backfill clip ever downloaded (found 29 Dec 2026).
    ai_set_clip_store(clip_store)
    app.include_router(notifications_api.router)
    app.include_router(diary_router)
    app.include_router(wasted_router)
    app.include_router(backup_router)
    app.include_router(restore_router)
    alert_channels.register("homeassistant", "Home Assistant",
                            homeassistant.send_alert, homeassistant.available,
                            ready=homeassistant.has_device, default_on=True,
                            replaces=homeassistant.replaces)
    live = getattr(app.state, "liveview", None)
    worker = getattr(app.state, "clip_worker", None)
    usb = register_usbdrive(app, session, clip_store)
    register_blinksettings(app, session)
    await notifications_poller.start_poller(
        session, clip_store,
        busy=lambda: bool((live and live.has_session())
                          or (worker and worker.in_flight)
                          or usb.changing()))
    # Watches everything above, and alerts admins to lasting problems.
    register_listener(notifications_poller.health_event)
    register_health(app, clip_store)
    register_arming(app, session)
    homeassistant.register(app, session, clip_store)
    register_highlights(app, clip_store)
    applehome.register(app, session, clip_store,
                       getattr(app.state, "liveview", None),
                       app.state.arming.controller)
    register_autobackup(app, clip_store)
    # HTTPS in a second thread (same app, lifespan off): iOS only shows
    # the share sheet for navigator.share on a secure origin, so the clip
    # Share button needs https:// to work on an iPhone. HTTP on 8090
    # keeps serving; this fails soft if the certs or port misbehave.
    app.state.https_server = tls.start_https_server(app, DATA_DIR)
    retry = asyncio.create_task(_until_blink_answers(app))
    log.info("all modules registered (accounts, clips, recording, live view, ai, notifications, UI)")

    yield

    retry.cancel()
    await notifications_poller.stop_poller()
    app.state.health.stop()
    app.state.arming.stop()
    app.state.homeassistant.stop()
    app.state.photos.stop()
    app.state.highlights.scheduler.stop()
    app.state.applehome.stop()
    app.state.autobackup.stop()
    # Stop the live view first: a recording in flight is saved into
    # the clip store before the store and worker go away.
    liveview = getattr(app.state, "liveview", None)
    if liveview is not None:
        liveview.shutdown()
    recording = getattr(app.state, "recording", None)
    if recording is not None:
        recording.stop()
    worker = getattr(app.state, "clip_worker", None)
    if worker is not None:
        worker.stop()


# No /docs: it would describe every address to anyone on the network, and it
# loads its page from the internet.
app = FastAPI(title="BlinkLocal", lifespan=lifespan, openapi_url=None)

# Accounts adds middleware, so it is registered at module level,
# right after the app is created and outside the lifespan: the auth-gate
# middleware and the ADMIN_EMAIL/ADMIN_PASSWORD admin bootstrap.
register_account(app)


class LoginRequest(BaseModel):
    otp: str | None = None


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.get("/api/certs/ca")
async def download_ca():
    """The local TLS CA certificate, for the one-off phone install.

    Once installed and trusted (iPhone: Settings > Downloaded Profile,
    then Settings > General > About > Certificate Trust Settings),
    https:// loads without a warning and the clip Share
    button can use navigator.share. Gated like the rest of /api: it
    hands out a public certificate, but not to just anyone.
    """
    ca = tls.cert_dir(DATA_DIR) / "ca.pem"
    if not ca.exists():
        raise HTTPException(404, "TLS is not enabled on this server")
    return FileResponse(ca, media_type="application/x-pem-file",
                        filename="BlinkLocalCA.pem")


@app.get("/api/certs/ca.mobileconfig")
async def download_ca_profile():
    """The CA as an installable iOS profile, no AirDrop needed.

    Signed in on the HTTP port (the phone cannot load the https one
    before the CA is trusted), tap this on the iPhone: Safari offers
    to install the profile, then Settings > General > About >
    Certificate Trust Settings switches it on. Inline, no attachment:
    iOS only shows its install prompt for a profile it renders.
    """
    ca = tls.cert_dir(DATA_DIR) / "ca.pem"
    if not ca.exists():
        raise HTTPException(404, "TLS is not enabled on this server")
    return Response(content=tls.ca_mobileconfig(ca),
                    media_type="application/x-apple-aspen-config")


@app.get("/api/status")
async def status(request: Request):
    """Full system status: the UI's Home and Devices views read the
    camera list, count and sync-module info from here (see BlinkSession
    .system_status)."""
    out = session.system_status()
    store = getattr(request.app.state, "clip_store", None)
    if store is not None:
        try:
            out["total"] = store.summary()["clips"]
        except Exception:  # noqa: BLE001 - a status poll must not 500
            out["total"] = None
    out["last_synced"] = clip_services.last_synced()
    out["ai_ready"] = ai_service.is_set_up()
    return out


def _require_admin_session(request: Request):
    """Fail-closed admin check for Blink sign-in/out.

    Does not rely on the auth-gate middleware (which passes when
    enforce_auth is off), so these endpoints stay admin-only.
    """
    user = account_auth.current_user(request)
    if user is None:
        raise HTTPException(401, "Sign in to the app first.")
    if user.get("role") != "admin":
        raise HTTPException(403, "Only an admin can sign the Blink account in or out.")
    return user


def _require_signed_in(request: Request):
    user = account_auth.current_user(request)
    if user is None:
        raise HTTPException(401, "Sign in to the app first.")
    return user


@app.post("/api/login")
async def login(request: Request, body: LoginRequest):
    # Starting a sign-in is admin-only. Entering a code for a sign-in
    # an admin already started is open to any signed-in app user.
    pending = getattr(session, "pending_otp", False)
    if body.otp and pending:
        _require_signed_in(request)
    else:
        _require_admin_session(request)
    ok = await session.login(otp=body.otp)
    if not ok:
        code = 401 if session.state == "needs_otp" else 502
        raise HTTPException(status_code=code, detail=session.error or "Login failed")
    # The clip worker picks the session up on its next poll from here.
    request.app.state.blink = session.blink
    return {"state": session.state}


@app.post("/api/logout")
async def logout(request: Request):
    """Drop the session and the cached tokens; the next status check
    shows logged out and login starts again from credentials."""
    _require_admin_session(request)
    session.blink = None
    session._pending = session._typed = None
    session.credentials_rejected = False
    session.rate_limited = False
    session.state = "logged_out"
    session.error = None
    request.app.state.blink = None
    if os.path.exists(TOKEN_FILE):
        try:
            os.remove(TOKEN_FILE)
        except OSError as exc:
            log.warning("token cache not removed: %s", exc)
    return {"state": session.state}


@app.get("/api/cameras")
async def cameras():
    if session.state != "logged_in":
        raise HTTPException(status_code=503, detail=session.error or "Not logged in")
    cams = session.camera_list()
    # The frontend reads .cameras off the response (api.js mock shape);
    # a bare list silently rendered as zero cameras.
    return {"count": len(cams), "cameras": cams}


# The web UI. Mounted last so the /api routes above keep priority; the
# UI is a single page with hash routing, so "/" is the only page needed.


@app.middleware("http")
async def _no_cache_ui(request, call_next):
    """Never let a browser heuristically cache the UI.

    StaticFiles sends ETag/Last-Modified but no Cache-Control, so
    Safari/Chrome apply heuristic freshness and kept serving last
    week's views.js after a deploy (the "old frontend" report).
    "no-cache" means revalidate on every load: cheap 304s when the
    file is unchanged, always the new file when it is not.
    """
    response = await call_next(request)
    path = request.url.path
    if path in ("/", "/version"):
        response.headers["Cache-Control"] = "no-store"
    elif path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.middleware("http")
async def _access_log(request, call_next):
    """Log every request with its scheme and referer.

    uvicorn's own access log never reaches the container logs, so the
    phone's traffic was invisible during the https/share debugging
    (29 December): this shows whether a request arrived over http or
    https and which page sent it.
    """
    response = await call_next(request)
    path = request.url.path
    # The Apple Home bridge asks every few seconds too.
    if path not in ("/api/health", "/applehome-bridge/sync"):
        client = request.client.host if request.client else "?"
        log.info("%s %s %s via %s from %s ref %s", request.method, path,
                 response.status_code, request.scope.get("scheme", "?"),
                 client, request.headers.get("referer", "-"))
    return response


app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")


@app.get("/", include_in_schema=False)
async def index():
    """The page, with the release version on every script and stylesheet
    address, so a browser can never pair a new page with old files."""
    html = (APP_DIR / "static" / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace("__VERSION__", ui_version())
                        .replace("__CA_NAME__", escape(_ca_name()))
                        .replace("__HTTPS_PORT__", str(_https_port())))


def _https_port() -> int:
    """The https port on the server's own address, for links to it."""
    port = os.environ.get("WEBAPP_HTTPS_PORT", "").strip()
    return int(port) if port.isdecimal() and 0 < int(port) < 65536 else 9443


@functools.lru_cache(maxsize=1)
def _ca_name() -> str:
    return tls.ca_name(DATA_DIR)


def ui_version() -> str:
    """A short fingerprint of the UI files. Changes when any of them do."""
    digest = hashlib.sha256()
    static = APP_DIR / "static"
    for path in sorted(p for p in static.rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(static)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


@app.get("/version", include_in_schema=False)
async def version():
    """What an open page compares itself with to know it is out of date."""
    return {"version": ui_version()}
