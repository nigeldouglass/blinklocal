"""Which alerts the Blink app sends, for everyone on the Blink account.

Blink decides which there are, so only the ones it returns are shown,
and only a name it returned is ever sent back.
"""

import logging
import re

from blinkpy import api

from .. import blinkask

log = logging.getLogger("blink_alerts")

# The names blinkpy's own description of the call gives. Any other keeps
# Blink's name, tidied up.
LABELS = {"motion": "Motion", "low_battery": "Low battery"}
MOTION = "motion"


def label(flag: str) -> str:
    if flag in LABELS:
        return LABELS[flag]
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", flag)
    text = " ".join(re.sub(r"[_\-.]+", " ", text).split()).lower()
    return text[:1].upper() + text[1:] if text else flag


def _flags(answer) -> dict:
    flags = answer.get("notifications") if isinstance(answer, dict) else None
    if not isinstance(flags, dict):
        raise blinkask.BlinkError(
            "Blink answered without its alert settings"
            + (f": {blinkask.message(answer)}" if blinkask.message(answer) else ".")
            + " Use the Blink app for them.")
    return flags


async def read(blink) -> dict:
    """Blink's own names -> True or False (or anything else it holds)."""
    return _flags(await blinkask.ask(lambda: api.request_notification_flags(blink)))


def view(flags: dict) -> dict:
    """What the page shows. Settings that aren't on or off are named but
    can't be changed here."""
    return {
        "alerts": [{"flag": k, "name": label(k), "on": v}
                   for k, v in flags.items() if isinstance(v, bool)],
        "other": [label(k) for k, v in flags.items() if not isinstance(v, bool)],
        "motion": flags.get(MOTION) if isinstance(flags.get(MOTION), bool) else None,
    }


async def change(blink, flag: str, on: bool) -> dict:
    """Change one, and return them all as Blink then gives them."""
    before = await read(blink)
    if not isinstance(before.get(flag), bool):
        raise KeyError(flag)
    if before[flag] is on:
        return before
    # blinkpy logs "No network_id or id in response" here: it looks for a
    # command number in an answer that has none. It is harmless.
    await blinkask.ask_http(
        lambda: api.request_set_notification_flag(blink, {flag: on}))
    try:
        after = await read(blink)
    except blinkask.BlinkError as exc:
        raise blinkask.BlinkError(
            "Blink took the change but has not confirmed it. Open this page "
            "again in a minute to see the setting.") from exc
    others = [k for k in before if k != flag and after.get(k) != before[k]]
    if others:
        log.warning("changing %s also changed %s", flag, ", ".join(others))
    if after.get(flag) is not on:
        raise blinkask.BlinkError(
            f"Blink still says it is {'off' if on else 'on'}. Try again in a "
            "minute, or use the Blink app.")
    return after
