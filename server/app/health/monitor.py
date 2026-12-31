"""The thread that watches, and the page's data."""

import logging
import threading
import time

from .. import config
from ..clips import index as clips_index
from . import checks as checks_mod
from . import events, facts, files, history, probes

log = logging.getLogger("blink_app.health")

LOOK_SECONDS = 60
PROBE_SECONDS = 5 * 60
SETTINGS = "settings.json"
DEFAULTS = {"alerts": True}

# Home shows these by itself, from the camera list.
ON_HOME = ("camera", "battery", "drive")
# What Home tells everyone; the rest only an admin can put right.
FOR_EVERYONE = ("blink", "sync")

_listeners = []


def register_listener(fn):
    """fn(event) hears about problems starting and ending. See the
    package's docstring for what an event holds."""
    if fn not in _listeners:
        _listeners.append(fn)


def get_settings():
    stored = files.read_json(SETTINGS)
    return {k: stored[k] if isinstance(stored.get(k), type(v)) else v
            for k, v in DEFAULTS.items()}


def update_settings(patch):
    settings = dict(get_settings(), **{k: v for k, v in patch.items()
                                       if k in DEFAULTS})
    files.write(SETTINGS, files.json.dumps(settings))
    return settings


class HealthMonitor:
    def __init__(self, app, clip_store, session=None):
        if session is None:
            from ..blink_client import session
        self._app = app
        self._store = clip_store
        self._session = session
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._tags = probes.TagCounter()
        self._probed = None         # results of the slower looks
        self._probed_at = 0
        self.history = history.History()
        self.problems = events.Problems()

    # -- lifecycle ----------------------------------------------------

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="health")
        self._thread.start()

    def stop(self, timeout=2):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self):
        # Let the rest of the app start first.
        wait = 15
        while not self._stop.wait(wait):
            wait = LOOK_SECONDS
            try:
                self.look()
            except Exception:  # noqa: BLE001 - one bad look must not end it
                log.exception("health check failed")

    # -- looking ------------------------------------------------------

    def look(self, now=None):
        """One round: slower looks if due, a reading for the history if
        due, then problems that opened or closed."""
        now = now or time.time()
        if self._probed is None or not 0 <= now - self._probed_at < PROBE_SECONDS:
            probed = self._probe()
            with self._lock:
                self._probed, self._probed_at = probed, now
        got = self.facts(now)
        blink = got["blink"]
        if blink["last_heard"]:
            self.problems.last_heard = blink["last_heard"]
            if (now - blink["last_heard"] < checks_mod.BLINK_QUIET
                    and self.history.due(now)):
                self.history.add(blink["cameras"], now)
        found = checks_mod.checks(got, now, self.problems.open_keys())
        send = self.problems.update(found, now, tell=get_settings()["alerts"],
                                    blink_listed=bool(blink["cameras"]))
        # Saved first: after a crash an alert may be missed, never repeated.
        self.problems.save()
        for event in send:
            self._tell(event)
        return send

    @staticmethod
    def _tell(event):
        log.info("health: %s %s", event["state"], event["key"])
        for fn in list(_listeners):
            try:
                fn(dict(event))
            except Exception:  # noqa: BLE001 - one listener must not stop others
                log.exception("a health listener failed")

    def _probe(self):
        out = {"ai": {"use": None, "address": None, "auto": None},
               "alerts": {"enabled": None, "answers": None, "address": None,
                          "last": None},
               "tags": {"untagged": None, "last_tagged": None},
               "library_bytes": None, "certificate_ends": None,
               "certificate": None}
        steps = {
            "alerts": probes.alerts,
            "tags": lambda: self._tags.count(
                self._store.all_clips() if self._store else []),
            "library_bytes": self._library_bytes,
            "certificate_ends": probes.certificate_ends,
            "certificate": probes.certificate_renewal,
        }
        try:
            out["ai"] = probes.ai_settings()
            if out["ai"]["use"] == "home":
                out["ai"]["answers"] = probes.ai_answers(out["ai"]["address"])
        except Exception as exc:  # noqa: BLE001 - shown as not known
            log.warning("AI server not checked: %s", exc)
        for name, step in steps.items():
            try:
                out[name] = step()
            except Exception as exc:  # noqa: BLE001 - shown as not known
                log.warning("%s not checked: %s", name, exc)
        return out

    def _library_bytes(self):
        from ..recording import cache
        return cache.usage(self._store)["bytes"] if self._store else None

    def facts(self, now=None):
        """Everything known now, with unix times."""
        now = now or time.time()
        with self._lock:
            probed = self._probed
            fresh = probed is not None and now - self._probed_at < 3 * PROBE_SECONDS
        probed = probed or {}
        blink = facts.blink(self._session)
        blink["last_heard"] = blink["last_heard"] or self.problems.last_heard
        try:
            clips = facts.last_clips(self._store)
            library = facts.library(self._store, now)
        except Exception:  # noqa: BLE001
            log.exception("clip library not read")
            clips, library = {}, {"failed": None, "failed_recently": 0,
                                  "waiting": None}
        for cam in blink["cameras"]:
            cam["last_clip"] = facts.iso(clips.get(cam["name"].casefold())) \
                or cam["last_record"]
            cam["battery_low"] = facts.battery_low(cam["battery"])
            cam["falling"] = self.history.falling(cam["id"], now)
        ai = dict(probed.get("ai") or {"use": None, "address": None, "auto": None})
        ai["answers"] = ai.get("answers") if fresh else None
        ai.update(probed.get("tags") or {"untagged": None, "last_tagged": None})
        # A clip tagged since is proof enough that it answers.
        if ai["answers"] is None and ai["last_tagged"] \
                and now - ai["last_tagged"] < PROBE_SECONDS:
            ai["answers"] = True
        alerts = dict(probed.get("alerts") or {
            "enabled": None, "answers": None, "address": None, "last": None})
        if not fresh:
            alerts["answers"] = None
        return {
            "blink": blink,
            "disk": facts.disk(config.DATA_DIR),
            "library": dict(library, bytes=probed.get("library_bytes"),
                            limit_bytes=self._limit()),
            "last_check": clips_index.last_answer.get("drive"),
            "certificate_ends": probed.get("certificate_ends"),
            "certificate": probed.get("certificate"),
            "ai": ai, "alerts": alerts, "probed": probed != {},
        }

    @staticmethod
    def _limit():
        try:
            from ..recording import service
            gb = (service.get_settings().get("cache") or {}).get("max_gb")
            return int(gb * 1024 ** 3) if gb else None
        except Exception:  # noqa: BLE001 - shown as not known
            return None

    # -- for the page -------------------------------------------------

    def report(self, admin, now=None):
        now = now or time.time()
        got = self.facts(now)
        found = checks_mod.checks(got, now, self.problems.open_keys())
        problems = [{k: c[k] for k in ("key", "kind", "title", "message", "link")}
                    for c in found if c["bad"]]
        unknown = []
        for c in found:
            if c["bad"] is None and c["name"] not in unknown:
                unknown.append(c["name"])
        blink, ai, alerts = got["blink"], got["ai"], got["alerts"]
        blink["last_heard"] = facts.iso(blink["last_heard"])
        ai["last_tagged"] = facts.iso(ai["last_tagged"])
        for key in ("last_check", "certificate_ends"):
            got[key] = facts.iso(got[key])
        got.pop("certificate")      # any trouble with it is in the problems
        for cam in blink["cameras"]:
            cam.pop("sync_id")
            cam.pop("last_record")
        if not admin:
            # Addresses and versions would help someone attack the server.
            ai.pop("address")
            alerts.pop("address")
            for thing in blink["cameras"] + blink["syncs"]:
                thing.pop("firmware")
        got.update(checked_at=facts.iso(now), problems=problems, unknown=unknown,
                   checking=not got.pop("probed"))
        if admin:
            got["settings"] = get_settings()
        return got

    def open_problems(self, admin):
        """For Home: what has been wrong for a while, leaving out what
        Home works out for itself."""
        return [{"key": p["key"], "kind": p.get("kind"), "title": p["title"],
                 "message": p.get("message") or "", "since": facts.iso(p.get("since"))}
                for p in self.problems.open() if p.get("kind") not in ON_HOME
                and (admin or p.get("kind") in FOR_EVERYONE)]
