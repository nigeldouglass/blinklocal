"""One arming change at a time, and what to tell people meanwhile.

A change is started and answered at once; Blink can take up to two
minutes, so the page asks again until it is no longer waiting. The state
shown is always the last one Blink gave, never the one asked for.

A target is "system:<network id>" or "camera:<camera id>".
"""

import asyncio
import logging
import threading
import time

from .. import blinkloop
from . import blink as calls
from . import store

log = logging.getLogger("arming")

# blinkpy itself waits up to 120 seconds for Blink to finish a command.
TIMEOUT_SECONDS = 200
# How long a failure stays on the page.
FAILURE_SHOWN_SECONDS = 1800


class NotAvailable(Exception):
    """Not signed in to Blink."""


class UnknownTarget(Exception):
    pass


class Waiting(Exception):
    """A change to the same thing has not finished."""


class Controller:
    def __init__(self, get_blink):
        self._get_blink = get_blink
        self._lock = threading.Lock()
        self._notes = {}       # target -> what is waiting or went wrong
        self._turn = None      # made on the Blink loop

    # ------------------------------------------------------------ state

    def blink(self):
        return self._get_blink()

    def system_targets(self) -> list[str]:
        blink = self.blink()
        return [f"system:{i}" for i in calls.systems(blink)] if blink else []

    def _find(self, target):
        """(object, name, current state) for a target."""
        blink = self.blink()
        if blink is None:
            raise NotAvailable("This server is not signed in to Blink.")
        kind, _, key = target.partition(":")
        if kind == "system":
            sync = calls.systems(blink).get(key)
            if sync is not None:
                return sync, str(sync.name or "").strip(), calls.system_armed(sync)
        elif kind == "camera":
            cam = calls.cameras(blink).get(key)
            if cam is not None:
                return cam, str(cam.name or "").strip(), calls.camera_on(cam)
        raise UnknownTarget("That is not on the Blink account.")

    def _note(self, target, now):
        with self._lock:
            note = self._notes.get(target)
            if note is None:
                return {"waiting": False, "want": None, "error": None}
            if not note["waiting"] and (
                    now is note["want"]
                    or time.time() - note["at"] > FAILURE_SHOWN_SECONDS):
                del self._notes[target]     # it came true, or is old news
                return {"waiting": False, "want": None, "error": None}
            return {k: note[k] for k in ("waiting", "want", "error")}

    def snapshot(self) -> dict:
        blink = self.blink()
        if blink is None:
            return {"available": False, "systems": [], "cameras": []}
        changes = store.last_changes()

        def entry(target, key):
            _, name, now = self._find(target)
            return {key: target.partition(":")[2], "name": name, "armed": now,
                    **self._note(target, now), "changed": changes.get(target)}

        return {
            "available": True,
            "systems": [entry(t, "id") for t in self.system_targets()],
            "cameras": [entry(f"camera:{i}", "camera_id")
                        for i in calls.cameras(blink)],
        }

    # ------------------------------------------------------------ change

    def start(self, target: str, want: bool, who: str, source: str = "manual"):
        """Begin a change. Returns a Future of True (done) or False."""
        thing, name, _ = self._find(target)
        with self._lock:
            if (self._notes.get(target) or {}).get("waiting"):
                raise Waiting(f"Still waiting for Blink about {name}.")
            self._notes[target] = {"waiting": True, "want": want, "error": None,
                                   "at": time.time()}
        log.info("%s %s asked for by %s (%s)", "arm" if want else "disarm",
                 target, who, source)
        return blinkloop.submit(
            self._run(self.blink(), thing, target, name, want, who, source))

    async def _run(self, blink, thing, target, name, want, who, source) -> bool:
        asked = time.time()
        error = result = None
        try:
            if self._turn is None:
                self._turn = asyncio.Lock()
            async with self._turn:
                change = (calls.set_system if target.startswith("system:")
                          else calls.set_camera)
                await asyncio.wait_for(change(blink, thing, want), TIMEOUT_SECONDS)
            result = "done"
        except calls.Unconfirmed as exc:
            result, error = "unconfirmed", str(exc)
        except calls.ArmError as exc:
            result, error = "failed", str(exc)
        except (asyncio.TimeoutError, TimeoutError):
            result, error = "failed", "Blink did not answer in time."
        except Exception as exc:  # noqa: BLE001 - shown on the page
            log.exception("%s could not be changed", target)
            result, error = "failed", f"Blink could not be reached ({type(exc).__name__})."
        try:
            store.record(target, name, want, who, source, result, error,
                         asked if source == "manual" and result != "failed" else None)
        except OSError:
            log.exception("the arming log could not be saved")
        with self._lock:
            if result == "done":
                self._notes.pop(target, None)
            else:
                self._notes[target] = {"waiting": False, "want": want,
                                       "error": error, "at": time.time()}
        log.log(logging.INFO if result == "done" else logging.WARNING,
                "%s %s by %s (%s): %s%s", "arm" if want else "disarm", target,
                who, source, result, f", {error}" if error else "")
        return result != "failed"
