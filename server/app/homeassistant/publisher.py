"""Keeps Home Assistant's copy of each camera up to date.

One thread. Once a minute it works out every camera's states from what
the app already knows (no extra calls to Blink) and sends the ones that
changed. Home Assistant forgets states set this way when it restarts, so
each look also asks for one of them back: if it has gone, all are sent
again. All are sent every half hour in any case.

When Home Assistant doesn't answer, the wait doubles up to 15 minutes.
"""

import collections
import logging
import re
import threading
import time
import unicodedata

from . import client, store
from .client import HomeAssistantError

log = logging.getLogger("homeassistant.publisher")

EVERY_SECONDS = 60
EVERYTHING_SECONDS = 1800
SLOWEST_SECONDS = 900
STATE_MAX = 255             # Home Assistant refuses a longer state
EVENT_KEPT_SECONDS = 600    # an older event is no longer news
RECENT_CLIP_SECONDS = 900
CLIPS_SEARCHED = 15         # per camera, for the newest one with tags


def slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_") or "camera"


def _short(text: str) -> str:
    return text if len(text) <= STATE_MAX else text[:STATE_MAX - 1].rstrip() + "…"


def camera_states(cam: dict, key: str, clips: list, get_record) -> dict:
    """entity id -> {state, attributes} for one camera. clips: its own,
    newest first. A value Blink has not given is "unknown"."""
    name = cam["name"]
    base = {"camera": name, "camera_id": str(cam["camera_id"])}
    out = {}

    def put(kind, what, state, label, **attributes):
        out[f"{kind}.blink_{key}_{what}"] = {
            "state": "unknown" if state is None else state,
            "attributes": {"friendly_name": f"{name} {label}", **base, **attributes}}

    online = cam.get("online")
    put("binary_sensor", "online",
        None if online is None else "on" if online else "off",
        "online", device_class="connectivity")

    # Most cameras report a word, and a word is not a percentage.
    battery = cam.get("battery")
    try:
        percent = int(battery)
    except (TypeError, ValueError):
        percent = None
    if percent is not None:
        put("sensor", "battery", str(percent), "battery", device_class="battery",
            unit_of_measurement="%", state_class="measurement")
    else:
        word = str(battery or "").strip().lower()
        put("binary_sensor", "battery_low",
            {"low": "on", "ok": "off"}.get(word), "battery low",
            device_class="battery")

    temperature = cam.get("temperature_c")
    put("sensor", "temperature",
        None if temperature is None else str(round(float(temperature), 1)),
        "temperature", device_class="temperature", unit_of_measurement="°C",
        state_class="measurement")

    put("sensor", "last_clip", clips[0]["timestamp"] if clips else None,
        "last clip", device_class="timestamp",
        **({"clip_id": clips[0]["id"]} if clips else {}))

    tagged = tagged_clip = None
    for clip in clips[:CLIPS_SEARCHED]:
        tagged = get_record(clip["id"])
        if tagged:
            tagged_clip = {"clip_id": clip["id"], "clip_time": clip["timestamp"]}
            break
    tags = [str(t) for t in (tagged or {}).get("tags") or []]
    summary = str((tagged or {}).get("summary") or "").strip()
    put("sensor", "last_tags",
        _short(", ".join(tags)) if tags else "none" if tagged else None,
        "last tags", icon="mdi:tag-multiple", tags=tags, **(tagged_clip or {}))
    put("sensor", "last_summary", _short(summary) or None, "last summary",
        icon="mdi:text", summary=summary, **(tagged_clip or {}))
    return out


class Publisher:
    def __init__(self):
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._events = collections.deque(maxlen=50)
        self._sent = {}             # entity id -> what Home Assistant has
        self._sent_to = None
        self._all_at = 0.0
        self._wait = EVERY_SECONDS
        self._next = 0.0
        self.session = self.clip_store = None
        self.last_ok = None         # for the settings page
        self.error = None

    def start(self, session, clip_store):
        self.session, self.clip_store = session, clip_store
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            name="homeassistant")
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def nudge(self):
        """The settings changed: look now, whatever the wait was."""
        self._wait, self._next, self._all_at = EVERY_SECONDS, 0.0, 0.0
        self.error = None
        self._wake.set()

    def status(self) -> dict:
        return {"last_ok": self.last_ok, "error": self.error,
                "sensors": len(self._sent)}

    # ------------------------------------------------------------- loop

    def _loop(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.step(time.time())
            except Exception:  # noqa: BLE001 - keep the publisher alive
                log.exception("Home Assistant update failed")
                self._next = time.time() + self._wait
            self._wake.wait(max(1.0, min(EVERY_SECONDS, self._next - time.time())))

    def step(self, now: float):
        """One look. Sends what is due, or nothing."""
        settings = store.get_settings()
        if not (store.configured() and settings["publish"]):
            self._next = now + EVERY_SECONDS    # nothing to do till nudged
        if not store.configured():
            self._events.clear()
            self._sent, self.last_ok, self.error = {}, None, None
            return
        if settings["url"] != self._sent_to:
            self._sent, self._sent_to, self._all_at = {}, settings["url"], 0.0
        if not settings["publish"]:
            self._events.clear()
            if self._sent:
                self._take_away()
            return
        # After a failure, new clips wait too: it is still not there.
        if self.error and now < self._next:
            return
        if not self._events and now < self._next:
            return
        try:
            self._send_events(now)
            if now >= self._next:
                self._send_states(now)
                self._next = now + EVERY_SECONDS
        except HomeAssistantError as exc:
            if self.error != str(exc):
                log.warning("Home Assistant: %s", exc)
            self.error = str(exc)
            self._next = now + self._wait
            self._wait = min(self._wait * 2, SLOWEST_SECONDS)
            return
        if self.error:
            log.info("Home Assistant answers again")
        self.error, self.last_ok, self._wait = None, now, EVERY_SECONDS

    # ----------------------------------------------------------- states

    def states(self) -> dict:
        from ..ai.service import get_record
        cams = self.session.camera_list() if self.session else []
        by_camera = collections.defaultdict(list)
        for clip in self.clip_store.all_clips() if self.clip_store else []:
            if clip.get("timestamp"):
                by_camera[str(clip.get("camera") or "").strip()].append(clip)
        out, used = {}, set()
        for cam in sorted(cams, key=lambda c: str(c["camera_id"])):
            key = slug(cam["name"])
            if key in used:
                key = f"{key}_{slug(cam['camera_id'])}"
            used.add(key)
            out.update(camera_states(cam, key, by_camera[cam["name"]], get_record))
        return out

    def _send_states(self, now):
        states = self.states()
        if not states and self._sent:
            # Signed out of Blink, or no cameras: say so, don't leave old
            # readings looking current.
            states = {k: dict(v, state="unavailable") for k, v in self._sent.items()}
        if not states:
            return
        everything = now - self._all_at >= EVERYTHING_SECONDS
        if not everything and self._sent:
            try:
                client.call("GET", f"/api/states/{next(iter(self._sent))}")
            except HomeAssistantError as exc:
                if exc.status != 404:
                    raise
                log.info("Home Assistant has restarted; sending every state again")
                everything = True
        if everything:
            self._sent = {k: None for k in self._sent}
        for entity, state in states.items():
            if self._sent.get(entity) != state:
                client.call("POST", f"/api/states/{entity}", state)
                self._sent[entity] = state
        for entity in [e for e in self._sent if e not in states]:
            self._remove(entity)
        if everything:
            self._all_at = now

    def _remove(self, entity):
        try:
            client.call("DELETE", f"/api/states/{entity}")
        except HomeAssistantError as exc:
            if exc.status != 404:
                raise
        self._sent.pop(entity, None)

    def _take_away(self):
        """Sensors were turned off."""
        try:
            for entity in list(self._sent):
                self._remove(entity)
        except HomeAssistantError as exc:
            log.warning("the sensors stay until Home Assistant restarts: %s", exc)
        self._sent, self.error, self.last_ok = {}, None, None

    # ----------------------------------------------------------- events

    def clip_tagged(self, clip: dict, tagged: dict, now: float | None = None):
        """Called from the tagging thread. Never raises, never waits."""
        try:
            if not (store.configured() and store.get_settings()["publish"]):
                return
            now = time.time() if now is None else now
            from datetime import datetime, timezone
            name = str(clip.get("camera") or "").strip()
            when = clip.get("timestamp")
            try:
                taken = datetime.fromisoformat(str(when))
                taken = taken if taken.tzinfo else taken.replace(tzinfo=timezone.utc)
                age = now - taken.timestamp()
            except ValueError:
                age = None
            cams = self.session.camera_list() if self.session else []
            base = store.get_settings()["app_url"]
            self._events.append((now, {
                "camera": name,
                "camera_id": next((str(c["camera_id"]) for c in cams
                                   if c["name"] == name), None),
                "clip_id": str(clip.get("id")),
                "clip_time": when,
                "tags": list(tagged.get("tags") or []),
                "summary": str(tagged.get("summary") or ""),
                # False when an old clip has only now been tagged.
                "recent": age is not None and age <= RECENT_CLIP_SECONDS,
                "url": f"{base}/#/clip/{clip.get('id')}" if base else None,
            }))
            if not self.error:
                self._next = 0.0        # its sensors have changed too
            self._wake.set()
        except Exception:  # noqa: BLE001 - tagging must not notice
            log.exception("clip event could not be queued")

    def _send_events(self, now):
        while self._events:
            queued, data = self._events[0]
            if now - queued <= EVENT_KEPT_SECONDS:
                client.call("POST", "/api/events/blink_clip", data)
            self._events.popleft()


publisher = Publisher()


def clip_tagged(clip, tagged):
    publisher.clip_tagged(clip, tagged)
