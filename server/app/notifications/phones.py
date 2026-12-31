"""One private ntfy account and topic for each person.

ntfy refuses everyone by default. Each person gets an account that can
only read one topic with a name nobody could guess. This app makes the
accounts through ntfy's admin API, with the admin sign-in it already
publishes with.
"""

import asyncio
import logging
import os
import re
import secrets

from . import ntfy, people, settings_store

log = logging.getLogger("notifications.phones")

# No 0/o, 1/l/i: these are typed on a phone from another screen.
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"


def _random(groups: int, size: int = 4) -> str:
    return "-".join("".join(secrets.choice(LETTERS) for _ in range(size))
                    for _ in range(groups))


def _username(user: dict) -> str:
    name = (user.get("name") or user.get("email", "").split("@")[0]).lower()
    name = re.sub(r"[^a-z0-9]+", "", name)[:20] or "phone"
    return f"{name}-{_random(1)}"


def get(user_id: str) -> dict | None:
    phone = people.get_extra(user_id, "phone")
    ok = isinstance(phone, dict) and all(
        isinstance(phone.get(k), str) and phone[k]
        for k in ("username", "password", "topic"))
    return phone if ok else None


def ready(user: dict) -> bool:
    return get(user.get("id", "")) is not None


async def ensure(phone: dict) -> None:
    """Make ntfy match phone, whatever it has now (its files may have
    been lost). Raises ntfy.NtfyError."""
    account = {"username": phone["username"], "password": phone["password"]}
    try:
        await ntfy.admin("POST", "/v1/users", account)
    except ntfy.NtfyError as exc:
        if exc.status != 409:  # 409: it is already there
            raise
        await ntfy.admin("PUT", "/v1/users", account)
    await ntfy.admin("PUT", "/v1/users/access", {
        "username": phone["username"], "topic": phone["topic"],
        "permission": "read-only"})


_making = asyncio.Lock()


async def set_up(user: dict) -> dict:
    """This person's phone account, made now if they have none."""
    async with _making:
        phone = get(user["id"]) or {
            "username": _username(user), "password": _random(4),
            "topic": "blink-" + _random(4)}
        await ensure(phone)
        people.set_extra(user["id"], "phone", phone)
    return phone


async def replace_password(user: dict) -> dict:
    async with _making:
        phone = get(user["id"])
        if phone is None:
            raise KeyError(user["id"])
        phone = {**phone, "password": _random(4)}
        await ensure(phone)
        people.set_extra(user["id"], "phone", phone)
    return phone


async def forget_missing(user_ids: set[str]) -> None:
    """Remove the ntfy account and choices of people whose app account
    has been deleted. One that ntfy can't delete now is tried again."""
    for user_id in people.known_ids():
        if user_id in user_ids:
            continue
        phone = get(user_id)
        if phone:
            try:
                await ntfy.admin("DELETE", "/v1/users", {"username": phone["username"]})
            except ntfy.NtfyError as exc:
                if exc.status not in (400, 404):  # not there any more
                    log.warning("could not remove an old ntfy account: %s", exc)
                    continue
        people.forget(user_id)
        log.info("removed the alert settings of a deleted account")


# ------------------------------------------------------------ what to type

def server_address(request_host: str = "") -> str:
    """The ntfy address as a phone on the home network sees it."""
    url = settings_store.ntfy_url()
    if url == settings_store.DEFAULT_NTFY_URL:
        url = (os.environ.get("NTFY_PUBLIC_URL", "").strip()
               or f"http://{request_host or 'localhost'}:"
                  f"{os.environ.get('NTFY_PORT', '').strip() or '8091'}")
    return url.rstrip("/")


def instant_on_iphone() -> bool:
    return bool(os.environ.get("NTFY_UPSTREAM", "").strip())
