"""What the bridge is told, and what it last reported.

The bridge asks every few seconds (bridge.py). It gets the state when
that has changed and the events since it last asked. Everything here
comes from what the app already knows: nothing asks Blink.
"""

import collections
import hashlib
import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone

from ..arming.service import NotAvailable, UnknownTarget
from ..health.facts import battery_low
from ..notifications import subjects
from . import snapshots, store
from .live import HomeLive

log = logging.getLogger("applehome.service")

# The bridge asks at least every 5 seconds.
CONNECTED_SECONDS = 30
# Older than this it is history, not news. Copying and tagging a clip
# takes longer than noticing it.
MOTION_SECONDS = 600
SUBJECT_SECONDS = 900
# Motion blinkpy reports with no clip time.
UNTIMED_SECONDS = 600


class OtherBridge(Exception):
    """A different copy of the bridge is running. The message is its
    computer's name."""


def _seconds(iso) -> float | None:
    try:
        moment = datetime.fromisoformat(str(iso))
    except ValueError:
        return None
    return (moment if moment.tzinfo else
            moment.replace(tzinfo=timezone.utc)).timestamp()


class Service:
    def __init__(self):
        self.session = self.clip_store = self.controller = None
        self.live = HomeLive(None)
        self._lock = threading.RLock()
        # A new id for each start, so an old cursor is never mistaken
        # for one of ours.
        self._boot = uuid.uuid4().hex[:8]
        self._count = 0
        self._events = collections.deque(maxlen=200)
        self._seen = {}             # camera -> clip times already told
        self._untimed = {}
        self._started = time.time()
        self._bridge = None         # what it last reported

    def start(self, session, clip_store, controller, live: HomeLive):
        self.session, self.clip_store = session, clip_store
        self.controller, self.live = controller, live
        self._started = time.time()
        live.start()

    def stop(self):
        self.live.shutdown()

    # ----------------------------------------------------------- state

    def cameras_now(self) -> list[dict]:
        return self.session.camera_list() if self.session else []

    def state(self) -> dict:
        """Everything Apple Home shows. A value Blink has not given is
        None, and left out of Home."""
        settings = store.get_settings()
        if not settings["enabled"]:
            return {"enabled": False}
        now = self.cameras_now()
        if now:
            settings = store.see_cameras(now)
        by_id = {str(c["camera_id"]): c for c in now}
        cameras = []
        for camera_id, known in settings["cameras"].items():
            if not known["on"]:
                continue
            cam = by_id.get(camera_id)
            temperature = cam.get("temperature_c") if cam else None
            battery = cam.get("battery") if cam else None
            cameras.append({
                "id": camera_id, "name": known["name"] or f"Camera {camera_id}",
                "model": str((cam or {}).get("camera_type") or ""),
                # False when it has left the account or Blink is signed out.
                "online": bool(cam) and cam.get("online") is not False,
                "battery_low": battery_low(battery.lower() if isinstance(battery, str)
                                           else battery),
                "temperature_c": (round(float(temperature), 1)
                                  if isinstance(temperature, (int, float)) else None),
            })
        shown = {c["id"]: c["name"] for c in cameras}
        return {
            "enabled": True, "reencode": settings["reencode"], "cameras": cameras,
            "systems": self._systems() if settings["arming"] else [],
            "arming": settings["arming"],
            "sensors": [{"id": s["id"], "camera_id": s["camera_id"],
                         "name": self.sensor_name(s, shown)}
                        for s in settings["sensors"]
                        if s["camera_id"] is None or s["camera_id"] in shown],
        }

    @staticmethod
    def sensor_name(sensor: dict, names: dict) -> str:
        what = sensor["subject"].capitalize()
        where = names.get(sensor["camera_id"])
        return f"{what} at {where}" if where else f"{what} at any camera"

    def _systems(self) -> list[dict]:
        out = []
        for target in self.controller.system_targets() if self.controller else []:
            try:
                _, name, armed = self.controller._find(target)
            except (NotAvailable, UnknownTarget):
                continue        # signed out in between
            note = self.controller._note(target, armed)
            out.append({"id": target.partition(":")[2], "name": name or "Blink",
                        "armed": armed,
                        "want": note["want"] if note["waiting"] else armed})
        return out

    def camera_shown(self, camera_id: str) -> str | None:
        """The name of a camera Apple Home may use, or None."""
        settings = store.get_settings()
        cam = settings["cameras"].get(camera_id)
        return cam["name"] if settings["enabled"] and cam and cam["on"] else None

    def picture(self, camera_id: str, width: int, height: int) -> bytes | None:
        name = self.camera_shown(camera_id)
        path = snapshots.newest(self.clip_store, camera_id, name) if name else None
        return snapshots.resized(path, width, height) if path else None

    def arm(self, network_id: str, armed: bool) -> None:
        """Through the app's own arming. Raises PermissionError when an
        admin has not allowed it, or arming's own exceptions."""
        settings = store.get_settings()
        if not (settings["enabled"] and settings["arming"] and self.controller):
            raise PermissionError("Arming from Apple Home is off.")
        self.controller.start(f"system:{network_id}", armed, "Apple Home")

    # ---------------------------------------------------------- events

    def _add(self, **event):
        with self._lock:
            self._count += 1
            self._events.append((self._count, event))

    def motion(self, found: dict, now: float | None = None):
        """Movement the app has just noticed (clips/index.py). blinkpy
        repeats a clip, so each counts once."""
        now = time.time() if now is None else now
        name = str(found.get("camera") or "").strip()
        settings = store.get_settings()
        camera_id = next((k for k, v in settings["cameras"].items()
                          if v["name"] == name and v["on"]), None)
        if not settings["enabled"] or camera_id is None:
            return
        times = {t for t in (_seconds(c.get("time")) for c in found.get("clips") or [])
                 if t is not None}
        with self._lock:
            if times:
                seen = self._seen.setdefault(camera_id, collections.deque(maxlen=50))
                # After a restart blinkpy lists the last clips again.
                fresh = [t for t in times if t not in seen
                         and now - t <= MOTION_SECONDS and t >= self._started - 60]
                seen.extend(sorted(t for t in times if t not in seen))
                if not fresh:
                    return
                at = max(fresh)
            else:
                if now - self._untimed.get(camera_id, 0) < UNTIMED_SECONDS:
                    return
                self._untimed[camera_id] = at = now
        self._add(type="motion", camera_id=camera_id, at=at)

    def clip_tagged(self, clip: dict, tagged: dict, now: float | None = None):
        """Never raises, never waits."""
        try:
            settings = store.get_settings()
            if not settings["enabled"] or not settings["sensors"]:
                return
            now = time.time() if now is None else now
            taken = _seconds(clip.get("timestamp"))
            if taken is None or now - taken > SUBJECT_SECONDS:
                return          # an old clip that has only now been tagged
            name = str(clip.get("camera") or "").strip()
            camera_id = next((k for k, v in settings["cameras"].items()
                              if v["name"] == name and v["on"]), None)
            if camera_id is None:
                return
            for sensor in settings["sensors"]:
                if sensor["camera_id"] in (None, camera_id) \
                        and subjects.seen(tagged.get("tags"), [sensor["subject"]]):
                    self._add(type="subject", sensor_id=sensor["id"], at=taken)
        except Exception:  # noqa: BLE001 - tagging must not notice
            log.exception("the Apple Home sensors were not told")

    def events_after(self, cursor: str | None) -> tuple[list[dict], str]:
        """What has happened since, and the new cursor. A bridge that has
        just started, or was away while this server restarted, starts
        from now."""
        boot, _, number = str(cursor or "").partition(":")
        with self._lock:
            here = f"{self._boot}:{self._count}"
            if boot != self._boot or not number.isdigit():
                return [], here
            return [dict(e) for n, e in self._events if n > int(number)], here

    @staticmethod
    def digest(state: dict) -> str:
        return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:16]

    # ---------------------------------------------------------- bridge

    def reported(self, instance: str, place: str, report: dict,
                 now: float | None = None) -> None:
        """Raises OtherBridge while another copy is running. A restart in
        the same place takes over at once."""
        now = time.time() if now is None else now
        with self._lock:
            old = self._bridge
            if (old and old["instance"] != instance and old["place"] != place
                    and now - old["seen"] <= CONNECTED_SECONDS):
                old["other"] = {"host": report.get("host", ""), "at": now}
                raise OtherBridge(old["report"].get("host") or "another computer")
            restarted = old is not None and old["instance"] != instance
            self._bridge = {"instance": instance, "place": place, "seen": now,
                            "report": report,
                            "other": None if restarted or not old else old.get("other")}
        if restarted:
            self.live.end_all("the bridge restarted")

    def bye(self, instance: str) -> None:
        with self._lock:
            if not self._bridge or self._bridge["instance"] != instance:
                return
            self._bridge = None
        self.live.end_all("the bridge stopped")

    def forget_bridge(self) -> None:
        """The token was cancelled."""
        with self._lock:
            self._bridge = None
        self.live.end_all("the bridge's token was cancelled")

    def bridge(self, now: float | None = None) -> dict:
        """For the settings page. Never the pairing code."""
        now = time.time() if now is None else now
        with self._lock:
            b = self._bridge
            if b is None:
                return {"connected": False, "seen": None}
            other = b.get("other")
            return {"connected": now - b["seen"] <= CONNECTED_SECONDS,
                    "seen": b["seen"],
                    "second_copy": other["host"] if other
                    and now - other["at"] <= CONNECTED_SECONDS else None,
                    **{k: v for k, v in b["report"].items() if k != "setup"},
                    "live": self.live.count()}

    def setup(self) -> dict | None:
        """The pairing code, held in memory only."""
        with self._lock:
            b = self._bridge
            if b is None or time.time() - b["seen"] > CONNECTED_SECONDS:
                return None
            return b["report"].get("setup")


service = Service()
