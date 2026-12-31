"""Pull the sync module local storage manifest into the clip index.

blinkpy: blink.refresh() builds a manifest at
sync._local_storage['manifest'], a set of LocalStorageMediaItem
objects. Each item has: id (int), name (friendly camera name),
created_at (datetime), size (KiB) and size_bytes, plus the download
methods used by downloader.py. The manifest carries no duration; that
comes from ffprobe after download.

The live item objects are also kept in an in-memory registry so the
download worker can find the item for a queued clip id.
"""

import asyncio
import collections
import logging
import time

from ..usbdrive import watch as usb_watch
from . import loop

log = logging.getLogger("blink_…ex")

# clip id (str) -> LocalStorageMediaItem, for the download worker.
_registry = {}

# One look at the drive at a time.
_refresh_lock = asyncio.Lock()

# Motion blinkpy has reported that the alerts have not read yet.
_detections = collections.deque(maxlen=200)

# Called with each piece of motion as it is noted, on the Blink loop, so
# they must be quick. For Apple Home, which works without alerts.
motion_listeners = []

# When Blink last answered, and when a USB drive last gave its clip list
# (unix times), for the system health page.
last_answer = {"blink": None, "drive": None}


def register_items(items):
    for item in items:
        _registry[str(item.id)] = item


def get_item(clip_id):
    return _registry.get(str(clip_id))


def item_for(rec):
    """The drive's item for a clip record, under Blink's id for it now."""
    return get_item(rec.get("drive_id") or rec["id"])


def record_from_item(item):
    """One manifest item -> an index record. Defensive about the
    fields: size is KiB in blinkpy, size_bytes the byte count."""
    size = getattr(item, "size_bytes", None)
    if size is None:
        size_kib = getattr(item, "size", None)
        if size_kib:
            size = int(size_kib) * 1024
    created = getattr(item, "created_at", None)
    timestamp = created.isoformat(timespec="seconds") if hasattr(created, "isoformat") else created
    camera = getattr(item, "name", None) or ""
    # Some Blink account names carry a trailing space ("Upper nest box ");
    # strip so the library's camera filter matches what the browser sends.
    camera = camera.strip() or f"Camera {item.id}"
    return {
        "id": str(item.id),
        "camera": camera,
        "event": "Motion",  # blinkpy's manifest has no event type; AI
        # AI tagging fills this in later.
        "timestamp": timestamp,
        "size": size,
    }


def _sync_modules(blink):
    """The sync module objects. blinkpy 0.26.2 keeps them in blink.sync
    (a CaseInsensitiveDict); reading a non-existent .syncs attribute made
    every manifest look empty and the clip library stayed at 0 clips.

    CaseInsensitiveDict is a MutableMapping, NOT a dict subclass: an
    isinstance(syncs, dict) check misses it, and list() over it yields
    the key strings instead of the module objects, so every manifest
    read as empty even though blinkpy had filled it (the 297-clips-
    indexed-0 bug)."""
    from collections.abc import Mapping

    syncs = getattr(blink, "sync", None) or getattr(blink, "syncs", None)
    if isinstance(syncs, Mapping):
        syncs = syncs.values()
    return list(syncs or [])


def _storage(sync):
    return getattr(sync, "_local_storage", None) or {}


def _items(blink):
    return [item for sync in _sync_modules(blink)
            for item in (_storage(sync).get("manifest") or [])]


def _note_detections(blink):
    """Queue what blinkpy has just marked as motion, for the alerts.

    Read straight after blinkpy looks for new clips, because the next
    look clears its motion flags."""
    for sync in _sync_modules(blink):
        records = getattr(sync, "last_records", None) or {}
        for name, moved in dict(getattr(sync, "motion", None) or {}).items():
            if not moved:
                continue
            clips = [r for r in records.get(name, []) if r.get("time")]
            _detections.append({
                "camera": str(name).strip(),
                "clips": [{"time": r["time"],
                           "on_drive": "local_storage" in str(r.get("clip"))}
                          for r in clips],
            })
            for listener in motion_listeners:
                try:
                    listener(dict(_detections[-1]))
                except Exception:  # noqa: BLE001 - alerts come first
                    log.exception("a motion listener failed")


def take_detections():
    """The motion noted since the last call, oldest first."""
    out = []
    while _detections:
        out.append(_detections.popleft())
    return out


async def _read_drive_space(sync):
    """Ask how full the USB drive is. blinkpy only asks when told to."""
    ask = getattr(sync, "update_local_storage_status", None)
    if ask is None:
        return
    try:
        status = await ask()
        log.info("USB drive: %s", {k: v for k, v in (status or {}).items()
                                   if "usb" in k or "backup" in k} or "no answer")
    except Exception as exc:  # noqa: BLE001 - only used for display
        log.warning("could not read the USB drive's space: %s", exc)


async def _refresh_manifest(blink):
    """On the blink loop: a full refresh. Returns (items, complete,
    camera names).

    blinkpy only ever adds to its clip list, so each refresh starts from
    an empty one. The old list goes back if the drive could not be read.
    complete is True only when every drive answered in full."""
    async with _refresh_lock:
        usb_watch.keep_off(blink)
        before = []
        for sync in _sync_modules(blink):
            storage = _storage(sync)
            old = storage.get("manifest")
            if old is not None:
                before.append((sync, storage, old))
                storage["manifest"] = type(old)()
        try:
            refreshed = await blink.refresh()
            asked = usb_watch.follow(blink)
            for sync in _sync_modules(blink):
                if getattr(sync, "local_storage", True):
                    await _read_drive_space(sync)
                if _storage(sync).get("manifest_stale") and hasattr(
                        sync, "update_local_storage_manifest"):
                    await sync.update_local_storage_manifest()
            for sync in asked:
                usb_watch.settled(sync)
        finally:
            complete = bool(before)
            nothing = False
            for sync, storage, old in before:
                new = storage.get("manifest")
                if old and (not new or storage.get("manifest_stale", True)):
                    known = {i.id for i in new or []}
                    merged = list(new or []) + [i for i in old
                                                if i.id not in known]
                    storage["manifest"] = type(old)(merged)
                    complete = False
                elif storage.get("manifest_stale", True):
                    complete = False
                elif not new:
                    # Just after a restart there is no old list to fall
                    # back on, and a missing drive may list nothing.
                    nothing = True
        _note_detections(blink)
        cameras = {str(name).strip() for sync in _sync_modules(blink)
                   for name in (getattr(sync, "cameras", None) or {})}
        if refreshed is True:
            last_answer["blink"] = time.time()
        if complete:
            last_answer["drive"] = time.time()
        return (_items(blink), complete and not nothing and refreshed is True,
                cameras)


async def _check_new(blink):
    """On the blink loop: ask only for new clips, which is far fewer
    requests than a full refresh. Returns (items, True when the drive
    answered)."""
    async with _refresh_lock:
        usb_watch.keep_off(blink)
        answered = True
        for sync in _sync_modules(blink):
            await sync.update_local_storage_manifest()
            if getattr(sync, "local_storage", False) \
                    and _storage(sync).get("manifest_stale", True):
                answered = False
            elif getattr(sync, "local_storage", False):
                last_answer["drive"] = time.time()
            if await sync.check_new_videos():
                last_answer["blink"] = time.time()
        _note_detections(blink)
        return _items(blink), answered


async def check_new_clips(blink, store=None, timeout=60):
    """A quick look for new clips between full refreshes. Any found join
    the index at once, so they are copied and tagged sooner. Returns
    False when the drive did not answer."""
    items, answered = await loop.run_async(_check_new(blink), timeout)
    fresh = [i for i in items if get_item(i.id) is None]
    if fresh:
        register_items(fresh)
        if store is not None:
            await asyncio.to_thread(
                store.merge_manifest, [record_from_item(i) for i in fresh])
    return answered


def refresh_index(blink, store, timeout=120):
    """Rebuild the JSON index from the sync module manifest. Returns
    the number of clips indexed. Raises whatever blinkpy raises if
    the session is not usable."""
    items, complete, cameras = loop.run_sync(_refresh_manifest(blink),
                                             timeout=timeout)
    if complete:
        _registry.clear()
    register_items(items)
    n = store.merge_manifest([record_from_item(i) for i in items],
                             complete=complete, cameras=cameras)
    log.info("indexed %d clips from the sync module manifest%s", n,
             "" if complete else " (partial)")
    return n
