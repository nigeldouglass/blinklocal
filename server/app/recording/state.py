"""Runtime state for the recording module, in data/recording/state.json.

Kept apart from the user's settings (settings.json) so the settings
file holds only what the user chose. Two things live here:

  evicted       clip ids the cache cleanup removed from local storage.
                Cleanup puts evicted clips back to state "indexed" so
                they can be re-downloaded by hand from the clip
                library, but the scheduler skips ids in this list so
                it does not immediately re-download what the cap just
                removed (that would fight the cap). Capped at 1000 ids,
                most recent kept.

  last_cleanup  when cleanup last ran and what it did
  last_pass     when the scheduler last ran and what it queued

All methods take the module lock; writes are atomic like the other
JSON stores here.
"""

import datetime as dt
import json
import os
import tempfile
import threading

from . import settings

MAX_EVICTED = 1000


def _now_iso():
    return dt.datetime.now().isoformat(timespec="seconds")


class RecordingState:
    def __init__(self, path=None):
        self.path = path or settings.state_file()
        self._lock = threading.Lock()
        self._data = {"evicted": [], "last_cleanup": None, "last_pass": None}
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for key in self._data:
                    if key in data:
                        self._data[key] = data[key]
        except (OSError, ValueError):
            pass
        if not isinstance(self._data.get("evicted"), list):
            self._data["evicted"] = []

    def _save(self):
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".state-",
                                   suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # -- eviction list ------------------------------------------------

    def is_evicted(self, clip_id):
        with self._lock:
            return str(clip_id) in self._data["evicted"]

    def evicted_ids(self):
        with self._lock:
            return list(self._data["evicted"])

    def mark_evicted(self, clip_ids):
        with self._lock:
            for clip_id in clip_ids:
                clip_id = str(clip_id)
                if clip_id in self._data["evicted"]:
                    self._data["evicted"].remove(clip_id)
                self._data["evicted"].append(clip_id)
            self._data["evicted"] = self._data["evicted"][-MAX_EVICTED:]
            self._save()

    # -- run history --------------------------------------------------

    def last_cleanup(self):
        with self._lock:
            return self._data.get("last_cleanup")

    def set_cleanup(self, result):
        with self._lock:
            self._data["last_cleanup"] = dict(result, at=_now_iso())
            self._save()

    def last_pass(self):
        with self._lock:
            return self._data.get("last_pass")

    def set_pass(self, result):
        with self._lock:
            self._data["last_pass"] = dict(result, at=_now_iso())
            self._save()