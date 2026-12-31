"""Accounts and settings module.

Self-contained: add two lines to main.py to wire it in. Owns the per-user sign-in,
the shared Blink session status and re-login, and the global "app"
settings in data/settings.json. No new pip dependencies.

Data lives in data/accounts/ (users.json, sessions.json; directory
0700, files 0600). The first admin is bootstrapped from ADMIN_EMAIL
and ADMIN_PASSWORD when no accounts exist yet.
"""

from fastapi import FastAPI

from . import auth
from .router import router


def register_account(app: FastAPI) -> None:
    """Wire the accounts module into the app. Call before startup."""
    from . import store

    store.ensure_dirs()
    auth.bootstrap_from_env()
    app.include_router(router)
    app.add_middleware(auth.AuthGateMiddleware)