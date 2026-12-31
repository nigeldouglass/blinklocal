"""Keeps blinkpy in step with the USB drive. Runs on the Blink loop, as
part of the normal refresh, and asks Blink for nothing extra.

blinkpy reads whether the drive is in use only when it signs in. So a
drive pulled out is asked for its clips for ever, and one put back after
a restart is never asked again. Blink's home screen, which comes with
every refresh, says whether the drive is in use now.

An ejected drive is used again when Blink lists it as in use after having
listed it as not in use. If Blink never stopped listing it, the eject may
not have happened, or the home screen may not show it. Then the drive is
asked for its clip list now and again, and an answer settles it.
"""

import logging
import time
from collections.abc import Mapping

from . import store

log = logging.getLogger("usb_drive")

ACTIVE = "active"
# Blink's answers can disagree for a moment after a change.
SETTLE_SECONDS = 60
FIRST_TRY_SECONDS = 10 * 60
SLOWEST_TRY_SECONDS = 60 * 60


def modules(blink) -> list:
    found = getattr(blink, "sync", None)
    return list(found.values()) if isinstance(found, Mapping) else []


def key(sync) -> str:
    return str(getattr(sync, "sync_id", None))


def cameras(sync) -> list[str]:
    return [str(n).strip() for n in (getattr(sync, "cameras", None) or {})]


def _listed(blink) -> dict:
    home = getattr(blink, "homescreen", None)
    found = home.get("sync_modules") if isinstance(home, dict) else None
    return {str(m.get("id")): m for m in found or [] if isinstance(m, dict)}


def in_use(blink, sync):
    """What the last home screen said: True, False, or None."""
    word = (_listed(blink).get(key(sync)) or {}).get("local_storage_status")
    return word == ACTIVE if isinstance(word, str) and word else None


def switch(sync, on: bool):
    """Have blinkpy use the drive, or leave it alone."""
    storage = getattr(sync, "_local_storage", None)
    if isinstance(storage, dict) and "status" in storage \
            and bool(storage["status"]) is not on:
        storage["status"] = on
        storage["manifest_stale"] = True


def keep_off(blink):
    """Before blinkpy looks: ejected drives are left alone."""
    for sync in modules(blink):
        if store.get(key(sync)):
            switch(sync, False)


def follow(blink, now=None):
    """After a new home screen: note which drives are in use. Returns the
    modules whose drive is worth asking, to settle an eject that Blink
    never confirmed. Pass each to settled() afterwards."""
    now = now or time.time()
    listed, asks = _listed(blink), []
    if not listed:
        return asks
    for sync in modules(blink):
        on = in_use(blink, sync)
        if on is None:
            continue
        entry = store.get(key(sync))
        if entry is None:
            storage = getattr(sync, "_local_storage", None) or {}
            if not on and storage.get("status"):
                log.warning("Blink lists the USB drive of %s as not in use",
                            getattr(sync, "name", ""))
            switch(sync, on)
            store.set_missing(key(sync), None if on or not storage.get(
                "compatible") else cameras(sync))
        elif not on:
            if not entry["seen_off"]:
                store.put(key(sync), dict(entry, seen_off=True))
        elif now - entry["at"] < SETTLE_SECONDS:
            pass
        elif entry["seen_off"]:
            back(sync, "Blink lists it as in use")
        elif now >= (entry["next_try"] or entry["at"] + FIRST_TRY_SECONDS):
            wait = min(FIRST_TRY_SECONDS * 2 ** (entry["tries"] + 1),
                       SLOWEST_TRY_SECONDS)
            store.put(key(sync), dict(entry, tries=entry["tries"] + 1,
                                      next_try=now + wait))
            switch(sync, True)
            asks.append(sync)
    # A module that was replaced will never have its old drive back.
    for gone in set(store.ejected()) - set(listed):
        log.info("sync module %s is not on the account; its drive is forgotten", gone)
        store.put(gone, None)
    return asks


def settled(sync):
    """After the drive was asked: it gave its list, or is still out."""
    storage = getattr(sync, "_local_storage", None) or {}
    if storage.get("manifest") and not storage.get("manifest_stale", True):
        back(sync, "it gave its clip list")
    else:
        switch(sync, False)


def back(sync, why):
    """The drive is in use again: carry on with it."""
    store.put(key(sync), None)
    store.set_missing(key(sync), None)
    switch(sync, True)
    log.info("the USB drive of %s is in use again: %s",
             getattr(sync, "name", ""), why)
