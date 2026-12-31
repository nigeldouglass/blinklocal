"""Ejecting and mounting a drive, one command at a time.

A command is started and answered at once. Blink can take two minutes,
so the page asks again until nothing is waiting. "Ejected" is only said
once Blink itself lists the drive as not in use.

The clip copier is told to leave the drive alone before anything is
checked, so no copy can start between the check and the eject.
"""

import asyncio
import logging
import threading
import time

from blinkpy import api

from .. import blinkask, blinkloop
from ..clips import index as clips_index
from ..health import facts
from . import store, watch

log = logging.getLogger("usb_drive")

# blinkpy itself waits up to 120 seconds for Blink to finish a command.
TIMEOUT_SECONDS = 180
# Blink can take a moment to show a change it has accepted.
READ_WAITS = (0, 5, 10)
# How long a failure stays on the page.
FAILURE_SHOWN_SECONDS = 1800


class NotNow(Exception):
    """Refused, for a reason that is shown to people."""


class NotFound(Exception):
    pass


class NotAvailable(Exception):
    """Not signed in to Blink."""


class Controller:
    def __init__(self, session, clip_store, recording=lambda: False):
        self._session = session
        self._clips = clip_store
        self._recording = recording
        self._lock = threading.Lock()
        self._notes = {}        # sync id -> {waiting, error, at}

    # ------------------------------------------------------------ state

    def _blink(self):
        if self._session.state != "logged_in" or self._session.blink is None:
            raise NotAvailable("This server is not signed in to Blink.")
        return self._session.blink

    def _find(self, sync_id):
        blink = self._blink()
        for sync in watch.modules(blink):
            if watch.key(sync) == str(sync_id) and self._has_drive(sync):
                return blink, sync
        raise NotFound("That sync module is not on the Blink account.")

    @staticmethod
    def _has_drive(sync):
        """False for cameras that act as their own sync module, and for
        modules with no USB port."""
        storage = getattr(sync, "_local_storage", None) or {}
        return bool(storage.get("compatible"))

    def changing(self) -> bool:
        with self._lock:
            return any(n["waiting"] for n in self._notes.values())

    def snapshot(self) -> dict:
        try:
            blink = self._blink()
        except NotAvailable:
            return {"available": False, "drives": []}
        known = {s["id"]: s for s in facts.blink(self._session)["syncs"]}
        clips = self._clips.all_clips() if self._clips else []
        drives = []
        for sync in watch.modules(blink):
            if not self._has_drive(sync):
                continue
            key = watch.key(sync)
            seen = known.get(key) or {"online": None, "drive": {}}
            drive, entry = seen["drive"], store.get(key)
            with self._lock:
                note = dict(self._notes.get(key) or {"waiting": None, "error": None})
            if note["error"] and time.time() - note["at"] > FAILURE_SHOWN_SECONDS:
                note["error"] = None
            # While it is being ejected it is still in use.
            out = entry is not None and note["waiting"] != "eject"
            cams = watch.cameras(sync)
            drives.append({
                "id": key, "name": str(getattr(sync, "name", "") or "Sync module").strip(),
                "online": seen["online"],
                "state": ("ejected" if entry["seen_off"] else "unconfirmed") if out
                else "unused" if drive.get("enabled") is False
                else "working" if drive.get("active") is True
                else "missing" if drive.get("active") is False else "unknown",
                "used_pct": drive.get("used_pct"), "full": drive.get("full"),
                "ejected_at": facts.iso(entry["at"]) if out else None,
                "ejected_by": entry["by"] if out else None,
                "only_on_drive": sum(store.on_drive_of(c, cams) for c in clips),
                "waiting": note["waiting"], "error": note["error"],
            })
        return {"available": True, "drives": drives}

    # ------------------------------------------------------------ change

    def why_not(self, cameras):
        """What is using the drive, or None."""
        if self._recording():
            return ("A live recording is being made. Stop it, or wait until it "
                    "is saved, then try again.")
        clips = self._clips.all_clips() if self._clips else []
        if any(c.get("state") == "downloading" and store.on_drive_of(
                dict(c, cached=False), cameras) for c in clips):
            return "A clip is being copied from the drive. Try again in a minute."
        from ..ai import backfill
        job = backfill.current_job()
        if job is not None and job.status()["running"] and any(
                store.on_drive_of(c, cameras) for c in job._targets()):
            return ("Clips are being tagged, and some of them still have to be "
                    "copied from the drive. Stop that under Tag older clips, or "
                    "wait until it has finished.")
        return None

    def start(self, sync_id, action: str, who: str):
        """Begin to "eject" or "mount". Returns a Future."""
        blink, sync = self._find(sync_id)
        key = watch.key(sync)
        was_on = bool(sync._local_storage.get("status"))
        with self._lock:
            if (self._notes.get(key) or {}).get("waiting"):
                raise NotNow("Still waiting for Blink. Give it a minute or two.")
            before = store.get(key)
            if action == "eject":
                if before and before["seen_off"]:
                    raise NotNow("The drive is already ejected.")
                if before is None and watch.in_use(blink, sync) is False:
                    raise NotNow("Blink says no working drive is plugged in, so "
                                 "there is nothing to eject.")
                cams = watch.cameras(sync)
                try:
                    store.put(key, store.new_entry(
                        str(getattr(sync, "name", "") or "").strip(), cams, who))
                except OSError as exc:
                    raise NotNow("This server could not save that the drive is "
                                 "ejected, so nothing was done. Check its disk "
                                 "space.") from exc
                reason = self.why_not(cams)
                if reason:
                    store.put(key, before)
                    raise NotNow(reason)
            self._notes[key] = {"waiting": action, "error": None, "at": time.time()}
        log.info("%s of the USB drive on %s asked for by %s", action, key, who)
        return blinkloop.submit(self._run(blink, sync, action, before, was_on))

    async def _run(self, blink, sync, action, before, was_on):
        key, error = watch.key(sync), None
        work = {"sent": False}
        try:
            await asyncio.wait_for(
                (self._eject if action == "eject" else self._mount)(blink, sync, work),
                TIMEOUT_SECONDS)
        except blinkask.BlinkError as exc:
            error = str(exc)
        except (asyncio.TimeoutError, TimeoutError):
            error = "Blink did not answer in time."
            if action == "eject" and work["sent"]:
                # It may still happen. Stay off the drive and say so.
                error = None
                work["keep"] = True
        except Exception as exc:  # noqa: BLE001 - shown on the page
            log.exception("%s of the USB drive did not work", action)
            error = f"Blink could not be reached ({type(exc).__name__})."
            work["keep"] = work["sent"]
        try:
            if action == "eject":
                if error and not work.get("keep"):
                    store.put(key, before)
                    watch.switch(sync, was_on)
                    error += " The drive has not been ejected, so leave it in."
                else:
                    watch.switch(sync, False)
                    error = None
        except OSError:
            log.exception("the state of the USB drive could not be saved")
        with self._lock:
            self._notes[key] = {"waiting": None, "error": error, "at": time.time()}
        log.log(logging.WARNING if error else logging.INFO, "%s of the USB drive: %s",
                action, error or ("done" if action == "mount" or
                                  (store.get(key) or {}).get("seen_off")
                                  else "asked for, not confirmed"))
        if action == "mount" and not error:
            # Copying carries on with the clips saved meanwhile.
            try:
                await clips_index.check_new_clips(blink, self._clips)
            except Exception as exc:  # noqa: BLE001 - the next refresh does it
                log.warning("the drive's clip list was not read yet: %s", exc)
        return error is None

    @staticmethod
    async def _home(blink, sync):
        """Ask Blink now whether the drive is in use. None: no answer."""
        before = getattr(blink, "homescreen", None)
        try:
            await blink.get_homescreen()
        except Exception as exc:  # noqa: BLE001 - same as no answer
            log.warning("the home screen could not be read: %s: %s",
                        type(exc).__name__, exc)
            return None
        return None if blink.homescreen is before else watch.in_use(blink, sync)

    async def _becomes(self, blink, sync, want: bool):
        """The last thing Blink said, stopping early once it is `want`."""
        now = None
        for wait in READ_WAITS:
            await asyncio.sleep(wait)
            answer = await self._home(blink, sync)
            now = now if answer is None else answer
            if now is want:
                break
        return now

    async def _backup_running(self, sync):
        """Blink copies the drive to its cloud for some accounts. The last
        status may be old, so a "yes" is asked again."""
        def running():
            status = getattr(sync, "local_storage_status", None)
            return isinstance(status, dict) and status.get("sm_backup_in_progress") is True
        if running():
            watch.switch(sync, True)
            await sync.update_local_storage_status()
        return running()

    async def _eject(self, blink, sync, work):
        # Any look at the drive under way finishes first, and none starts.
        async with clips_index._refresh_lock:
            if await self._backup_running(sync):
                raise blinkask.BlinkError(
                    "Blink is backing the drive up. Try again when it has finished.")

            def send():
                work["sent"] = True
                return api.request_local_storage_eject(
                    blink, sync.network_id, sync.sync_id)

            answer = refused = None
            try:
                answer = await blinkask.ask(send)
            except blinkask.NoAnswer as exc:
                refused = exc           # it may have arrived all the same
            except blinkask.BlinkError:
                work["sent"] = False    # busy: Blink did not take it
                raise
            if blinkask.message(answer) and "id" not in answer:
                refused = blinkask.BlinkError(f"Blink refused: {blinkask.message(answer)}.")
            worked = await blinkask.outcome(blink, answer)
            on = await self._becomes(blink, sync, False)
            if on is False:
                entry = store.get(watch.key(sync))
                if entry:
                    store.put(watch.key(sync), dict(entry, seen_off=True))
            elif refused:
                raise refused
            elif worked is False:
                raise blinkask.BlinkError("The sync module could not eject the drive.")
            # Otherwise Blink took it but does not show it yet: the page
            # says it is not confirmed.

    async def _mount(self, blink, sync, work):
        async with clips_index._refresh_lock:
            entry = store.get(watch.key(sync))
            if await self._home(blink, sync) is True and (
                    entry is None or entry["seen_off"]):
                watch.back(sync, "it was in use already")
                return
            work["sent"] = True
            answer = refused = None
            try:
                answer = await blinkask.ask(lambda: api.request_local_storage_mount(
                    blink, sync.network_id, sync.sync_id))
            except blinkask.NoAnswer as exc:
                refused = exc
            if blinkask.message(answer) and "id" not in answer:
                refused = blinkask.BlinkError(f"Blink refused: {blinkask.message(answer)}.")
            worked = await blinkask.outcome(blink, answer)
            on = await self._becomes(blink, sync, True)
            if on is True and (not refused or entry is None or entry["seen_off"]):
                watch.back(sync, "mounted")
                return
            if on is False and entry and not entry["seen_off"]:
                store.put(watch.key(sync), dict(entry, seen_off=True))
            if refused:
                raise refused
            raise blinkask.BlinkError(
                "The sync module could not use the drive. Check it is pushed in "
                "all the way, then try again." if worked is False else
                "Blink does not list the drive as working yet. Check it is plugged "
                "in to the sync module. This app looks again every few minutes and "
                "carries on by itself once it is.")
