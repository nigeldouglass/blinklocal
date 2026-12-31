"""Takes the photos that are due, one camera at a time.

A thread looks at the clock every 20 seconds. It never asks Blink anything
unless a photo is due, and each photo is tried once: a camera that is busy,
offline or silent is left until its next time.
"""

import datetime as dt
import json
import logging
import os
import threading

from .. import camera_use
from ..camthumbs import capture, settings_store as picture_settings
from . import plan, settings_store, store as store_mod

log = logging.getLogger("blinklocal.photos")

TICK_SECONDS = 20
SPREAD = dt.timedelta(seconds=60)       # between waking two cameras
MIN_GAP = dt.timedelta(minutes=30)      # between waking the same one
# A camera picture this much older than the set time still serves as the
# photo, and a refresh this close is worth waiting for.
REUSE = dt.timedelta(minutes=10)
REFRESH_TAKES = dt.timedelta(minutes=15)
UTC = dt.timezone.utc


def _time(text):
    try:
        got = dt.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return got.astimezone(UTC)


class Runner:
    def __init__(self, photos, clips, cameras, live=lambda: False,
                 copying=lambda: False, now=None, take=None):
        self.photos = photos
        self.clips = clips
        self.cameras = cameras
        self.live = live
        self.copying = copying
        self.now = now or (lambda: dt.datetime.now(UTC))
        self.take = take or self._take
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._state = self._load()
        self._waiting = {}           # camera -> (time due, why it waits)
        self._last_wake = None
        self._tidied = None

    # --------------------------------------------------------- lifecycle

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="regular-photos")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the next look must still happen
                log.exception("regular photos: a look at the clock failed")

    # ------------------------------------------------------------- state

    @staticmethod
    def _file():
        return os.path.join(store_mod.root(), "state.json")

    def _load(self):
        try:
            with open(self._file(), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if isinstance(v, dict)}

    def _note(self, cid, **changes):
        with self._lock:
            self._state[cid] = {**self._state.get(cid, {}), **changes}
            try:
                store_mod.write_json(self._file(), self._state)
            except OSError as exc:
                log.warning("photo state not saved: %s", exc)

    def last(self, cid):
        """What happened last time, for the settings page."""
        with self._lock:
            got = dict(self._state.get(cid, {}))
        return {k: got.get(k) for k in ("time", "ok", "message")}

    def _done(self, cid, slot, ok, message, **more):
        self._waiting.pop(cid, None)
        self._note(cid, slot=slot.isoformat(), time=self.now().isoformat(),
                   ok=ok, message=message, **more)
        if not ok:
            log.info("no photo from camera %s: %s", cid, message)

    # -------------------------------------------------------------- work

    def tidy_soon(self):
        self._tidied = None

    def tick(self):
        now = self.now()
        settings = settings_store.load()
        today = now.astimezone().date()
        if self._tidied != today:
            self._tidied = today
            self.photos.tidy(settings, now)

        due = []
        for cid, cfg in settings["cameras"].items():
            state = self._state.get(cid, {})
            since = _time(cfg.get("since"))
            slot = plan.due(cfg, now, _time(state.get("slot")), since)
            if slot:
                due.append((slot, cid))
            waited = self._waiting.get(cid)
            if waited and waited[0] != slot:
                self._waiting.pop(cid)      # its time has gone by
                if slot is None and not (since and since >= waited[0]):
                    self._done(cid, waited[0], False, waited[1])
        if not due:
            return
        due.sort()

        why = self._hold(now)
        if why:
            for slot, cid in due:
                self._waiting[cid] = (slot, why)
            return
        cameras = {str(c["camera_id"]): c for c in self.cameras()}
        if not cameras:
            for slot, cid in due:
                self._waiting[cid] = (slot, "This server was not signed in to Blink.")
            return
        for slot, cid in due:
            if self._one(cid, slot, now, cameras):
                return              # a camera was woken: the rest wait a minute

    def _hold(self, now):
        """A reason to leave every camera alone for now, or None."""
        if self._last_wake and dt.timedelta(0) <= now - self._last_wake < SPREAD:
            return "Other cameras were still taking their photos."
        if self.live():
            return "A live view was open."
        if self.copying():
            return "Clips were being copied from the USB drive."
        if camera_use.in_use() or self._refresh_near(now):
            return "The camera pictures were being updated."
        return None

    @staticmethod
    def _refresh_near(now):
        """Whether the daily picture update is about to run or running. It
        wakes every camera, so its pictures are used instead."""
        s = picture_settings.get_settings()
        local = now.astimezone()
        if not s["auto"] or s["source"] != "live" or \
                s["last_run"] == local.date().isoformat():
            return False
        hour, minute = s["time"].split(":")
        at = local.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
        return at - REUSE <= local < at + REFRESH_TAKES

    def _one(self, cid, slot, now, cameras):
        """Deal with one due photo. True when the camera was woken."""
        state = self._state.get(cid, {})
        if store_mod.disk_low():
            self._done(cid, slot, False,
                       "The server's disk is nearly full, so no photo was taken.")
            return False
        if self._reuse(cid, slot, now, state):
            return False
        cam = cameras.get(cid)
        if cam is None:
            self._done(cid, slot, False, "This camera is not on the Blink account.")
            return False
        if cam.get("online") is False:
            self._done(cid, slot, False, "The camera was offline.")
            return False
        woken = _time(state.get("woken"))
        if woken and dt.timedelta(0) <= now - woken < MIN_GAP:
            self._done(cid, slot, False, "The last photo was less than half an hour before.")
            return False

        # Written down first: a crash or restart must not wake it again.
        self._last_wake = now
        self._waiting.pop(cid, None)
        self._note(cid, slot=slot.isoformat(), woken=now.isoformat(), ok=False,
                   time=now.isoformat(), message="The server stopped before the photo was saved.")
        old = {state.get("print"), store_mod.fingerprint(capture.thumb_path(cid))
               if capture.has_thumb(cid) else None}
        try:
            path = self.take(cid)
        except capture.CaptureError as exc:
            self._done(cid, slot, False, _sentence(exc))
            return True
        except Exception as exc:  # noqa: BLE001 - whatever Blink answered
            log.warning("photo from camera %s failed: %s: %s", cid,
                        type(exc).__name__, exc)
            self._done(cid, slot, False,
                       "The camera did not answer. It may have been busy or offline.")
            return True
        self._keep(cid, slot, self.now(), path, "schedule", old - {None})
        self._last_wake = self.now()
        return True

    def _reuse(self, cid, slot, now, state):
        """Use the camera picture when it was taken for about this time."""
        info = capture.meta(cid) or {}
        when = _time(info.get("updated_at"))
        if info.get("source") != "live" or when is None or \
                not slot - REUSE <= when <= now or not capture.has_thumb(cid):
            return False
        path = capture.thumb_path(cid)
        mark = store_mod.fingerprint(path)
        if mark is None:
            return False
        if mark == state.get("print"):
            self._done(cid, slot, True, "The photo just before this time was kept.")
        else:
            self._keep(cid, slot, when, path, "refresh", set())
        return True

    def _keep(self, cid, slot, when, path, source, old):
        mark = store_mod.fingerprint(path)
        if mark is None:
            self._done(cid, slot, False, "The camera sent a picture that can't be read.")
        elif mark in old:
            self._done(cid, slot, False,
                       "The camera sent its previous picture again, so it was not kept.")
        else:
            try:
                self.photos.add(cid, when, path, source)
            except OSError as exc:
                log.warning("photo from camera %s not saved: %s", cid, exc)
                self._done(cid, slot, False, "The photo could not be saved.")
                return
            self._done(cid, slot, True, "", print=mark)

    def _take(self, cid):
        return capture.capture(cid, "live", self.clips, {}, live_busy=self.live)


def _sentence(exc):
    text = str(exc).strip()
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")
