"""The user store: who can sign in to the web app.

The plan wants one account per family member, created by the
admin, with password hashing and roles. Users live in data/accounts/
users.json (directory 0700, file 0600), passwords as PBKDF2-HMAC-SHA256
with a per-user salt. No new pip dependencies: hashlib and secrets only.

DATA_DIR is read on every call (not at import) so tests can point the
module at a temporary directory.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from typing import Any

log = logging.getLogger("account.store")

PBKDF2_ITERATIONS = 200_000
ROLES = ("admin", "user")
MIN_PASSWORD = 8
MAX_PASSWORD = 128
MAX_NAME = 60
MAX_EMAIL = 254
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_lock = threading.Lock()


class LastAdmin(ValueError):
    """Refused: nobody would be left to look after the app."""

    def __init__(self) -> None:
        super().__init__("That is the last active admin. Make someone else an admin first.")


# --- paths -----------------------------------------------------------------


# moments: grouped clips play one after another as one video.
# moments_cameras: a group can hold clips from several cameras.
# moments_gap: how many seconds apart its clips can be.
PREFERENCES: dict[str, bool | int] = {
    "moments": True, "moments_cameras": True, "moments_gap": 45}
MOMENT_GAPS = (15, 30, 45, 60, 120, 300, 600)


def data_dir() -> str:
    return os.environ.get("DATA_DIR", "/data")


def accounts_dir() -> str:
    return os.path.join(data_dir(), "accounts")


def users_path() -> str:
    return os.path.join(accounts_dir(), "users.json")


def ensure_dirs() -> None:
    os.makedirs(accounts_dir(), mode=0o700, exist_ok=True)
    try:
        os.chmod(users_path(), 0o600)
    except OSError:
        pass


# --- password hashing --------------------------------------------------------


def hash_password(password: str) -> dict[str, str]:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return {
        "algo": "pbkdf2-sha256",
        "iterations": str(PBKDF2_ITERATIONS),
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(digest).decode("ascii"),
    }


def verify_password(password: str, record: dict[str, str]) -> bool:
    try:
        iterations = int(record.get("iterations", PBKDF2_ITERATIONS))
        salt = base64.b64decode(record["salt"])
        expected = base64.b64decode(record["hash"])
    except (KeyError, TypeError, ValueError):
        return False
    got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(got, expected)


# --- validation ---------------------------------------------------------------


def _validate_password(password: str) -> None:
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ValueError(f"Password must be {MIN_PASSWORD} to {MAX_PASSWORD} characters.")


def _validate_email(email: str) -> str:
    if not isinstance(email, str):
        raise ValueError("Email is required.")
    email = email.strip().lower()
    # The length goes first: the pattern is slow on a very long value.
    if len(email) > MAX_EMAIL or not _EMAIL_RE.match(email):
        raise ValueError("Email is not a valid address.")
    return email


def _validate_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ValueError("Name must be text.")
    name = " ".join(name.split())
    if len(name) > MAX_NAME:
        raise ValueError(f"Name must be {MAX_NAME} characters or fewer.")
    return name


def _is_working_admin(user: dict[str, Any]) -> bool:
    return user.get("role") == "admin" and not user.get("disabled")


def _keep_an_admin(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> None:
    """Checked under the lock: http and https requests run in two threads,
    so two admins could otherwise remove each other at the same moment."""
    if any(map(_is_working_admin, before)) and not any(map(_is_working_admin, after)):
        raise LastAdmin()


def _validate_role(role: Any) -> str:
    if role not in ROLES:
        raise ValueError(f"Role must be one of: {', '.join(ROLES)}.")
    return role


# --- storage ------------------------------------------------------------------


def _read() -> list[dict[str, Any]]:
    try:
        with open(users_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return []
    except (json.JSONDecodeError, OSError):
        try:
            backup = users_path() + ".corrupt"
            os.replace(users_path(), backup)
            log.error("users.json was unreadable; copied to %s", backup)
        except OSError:
            pass
        return []
    return data.get("users", []) if isinstance(data, dict) else []


def _write(users: list[dict[str, Any]]) -> None:
    ensure_dirs()
    directory = accounts_dir()
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".users-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "users": users}, fh, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, users_path())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def list_users() -> list[dict[str, Any]]:
    with _lock:
        return sorted(_read(), key=lambda u: u.get("created_at", 0))


def get_user(user_id: str) -> dict[str, Any] | None:
    for user in _read():
        if user["id"] == user_id:
            return user
    return None


def get_user_by_email(email: str) -> dict[str, Any] | None:
    email = email.strip().lower()
    for user in _read():
        if user["email"] == email:
            return user
    return None


def create_user(email: str, password: str, name: str = "", role: str = "user") -> dict[str, Any]:
    email = _validate_email(email)
    _validate_password(password)
    role = _validate_role(role)
    name = _validate_name(name)
    with _lock:
        users = _read()
        if any(u["email"] == email for u in users):
            raise ValueError("An account with that email already exists.")
        now = time.time()
        user = {
            "id": uuid.uuid4().hex,
            "email": email,
            "name": name,
            "role": role,
            "disabled": False,
            "password": hash_password(password),
            "created_at": now,
            "updated_at": now,
            "last_login_at": None,
        }
        users.append(user)
        _write(users)
    log.info("created account %s (%s)", email, role)
    return user


def update_user(user_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Admin edit: name, role, disabled, or a new password. Partial allowed.

    Raises LastAdmin rather than leave the app with no working admin."""
    with _lock:
        users = _read()
        before = [dict(u) for u in users]
        user = next((u for u in users if u["id"] == user_id), None)
        if user is None:
            raise KeyError(user_id)
        if "name" in patch:
            user["name"] = _validate_name(patch["name"])
        if "role" in patch:
            user["role"] = _validate_role(patch["role"])
        if "disabled" in patch:
            user["disabled"] = bool(patch["disabled"])
        _keep_an_admin(before, users)
        if "password" in patch:
            _validate_password(patch["password"])
            user["password"] = hash_password(patch["password"])
        user["updated_at"] = time.time()
        _write(users)
    return user


def set_preferences(user_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """A person's own choices, which follow them to every device."""
    for key, value in patch.items():
        known = type(value) is type(PREFERENCES.get(key))
        if not known or (key == "moments_gap" and value not in MOMENT_GAPS):
            raise ValueError(f"Unknown preference or value: {key}")
    with _lock:
        users = _read()
        user = next((u for u in users if u["id"] == user_id), None)
        if user is None:
            raise KeyError(user_id)
        user["preferences"] = {**(user.get("preferences") or {}), **patch}
        _write(users)
    return user


def delete_user(user_id: str) -> None:
    with _lock:
        users = _read()
        kept = [u for u in users if u["id"] != user_id]
        if len(kept) == len(users):
            raise KeyError(user_id)
        _keep_an_admin(users, kept)
        _write(kept)


def touch_last_login(user_id: str) -> None:
    with _lock:
        users = _read()
        for user in users:
            if user["id"] == user_id:
                user["last_login_at"] = time.time()
                _write(users)
                return


def last_active_admin_id(except_id: str | None = None) -> str | None:
    """An admin that stays enabled, so guards can protect the last one."""
    for user in _read():
        if user["role"] == "admin" and not user.get("disabled") and user["id"] != except_id:
            return user["id"]
    return None


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    """The user without the password record, for API responses."""
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user.get("name", ""),
        "role": user["role"],
        "disabled": bool(user.get("disabled", False)),
        "created_at": user.get("created_at"),
        "last_login_at": user.get("last_login_at"),
        "preferences": {**PREFERENCES, **(user.get("preferences") or {})},
    }