"""Asking for a signed-in person's own password again, before something
that an unlocked phone should not be enough for."""

from fastapi import HTTPException

from . import auth, store


def check_own_password(user, password):
    # Counted per account, together with the tries on the password page.
    key = "password:" + str(user.get("id"))
    try:
        auth.check_not_locked_out(key)
    except ValueError as exc:
        raise HTTPException(429, str(exc).replace("sign-ins", "tries")) from exc
    full = store.get_user(user.get("id") or "")
    if full is None or not store.verify_password(password, full["password"]):
        auth.record_failed_attempt(key)
        raise HTTPException(403, "That password is not correct.")
    auth.clear_attempts(key)
