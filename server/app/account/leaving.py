"""What else goes when an account is removed.

The name, password and preferences are in the account itself. This clears
the rest: the private ntfy account and alert choices, the Home Assistant
devices, and the record of alerts sent. Favourites stay, because a star
belongs to the household (see clips/keep.py).

An ntfy account that can't be deleted now is tried again by the alert
delivery loop, which looks for people without an account.
"""

import logging

log = logging.getLogger("account.leaving")


async def clean_up(user_id: str) -> None:
    # Imported here because these packages import this one.
    from ..homeassistant import store as homeassistant
    from ..notifications import people, phones, state

    try:
        await phones.forget_missing(set(people.known_ids()) - {user_id})
    except Exception:  # noqa: BLE001 - do the rest whatever happens
        log.exception("the alert settings of a removed account are still there")
    for forget in (homeassistant.forget, state.forget):
        try:
            forget(user_id)
        except Exception:  # noqa: BLE001
            log.exception("something of a removed account is still there")
