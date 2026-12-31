"""Puts an unpacked backup in place as the app starts.

main.py calls run() before it imports anything else, so no other part of
the app has read or can write these files yet. The new files were unpacked
to data/restore/ready/ beforehand and are only moved here, which is quick.

What a file replaces is moved to data/restore/previous-<time>/. If
anything goes wrong everything is moved back. run() never raises: the app
must start whatever is in the folder.
"""

import datetime as dt
import json
import logging
import os
import shutil

from . import checks, layout

log = logging.getLogger("blinklocal.restore")

KEEP_PREVIOUS = 3
MAX_TRIES = 2


def folder(data_dir):
    return os.path.join(data_dir, "restore")


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def _save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _exists(path):
    return os.path.lexists(path)


class _Move:
    """Moves that can all be taken back."""

    def __init__(self, data_dir, previous):
        self.data_dir, self.previous, self.undo = data_dir, previous, []

    def put_aside(self, name):
        path = os.path.join(self.data_dir, name)
        if _exists(path):
            kept = os.path.join(self.previous, name)
            os.makedirs(os.path.dirname(kept), mode=0o700, exist_ok=True)
            os.replace(path, kept)
            self.undo.append((kept, path))

    def put(self, source, name):
        path = os.path.join(self.data_dir, name)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        os.replace(source, path)
        self.undo.append((path, source))

    def back(self):
        for now, before in reversed(self.undo):
            try:
                os.replace(now, before)
            except OSError as exc:
                log.error("%s could not be moved back: %s", now, exc)


def _merge_index(data_dir, move, clips):
    """Add the backup's clips whose video is here now. A clip the app
    already lists keeps its own record."""
    path = os.path.join(data_dir, layout.INDEX)
    index = _load(path, {})
    if not isinstance(index.get("clips"), dict):
        index = {"updated_at": None, "clips": {}}
    added = 0
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    def there(cid, end):
        return os.path.isfile(os.path.join(data_dir, "clips", cid + end))

    for cid, rec in clips.items():
        if cid in index["clips"] or not there(cid, ".mp4"):
            continue
        rec = {k: v for k, v in rec.items()
               if k not in ("gone_at", "gone_lost", "gone_of", "missing_checks")}
        # Not known to be on the USB drive until the drive says so, and
        # wanted, so the app doesn't ask whether to delete it.
        rec.update(cached=True, state="done", error=None, in_manifest=False,
                   thumbnail_cached=there(cid, ".jpg"), share_cached=there(cid, "_share.mp4"),
                   keep_copy=rec.get("keep_copy") or {"by": "", "at": now})
        index["clips"][cid] = rec
        added += 1
    for cid, rec in index["clips"].items():
        if isinstance(rec, dict) and not rec.get("cached") and there(cid, ".mp4"):
            rec.update(cached=True, state="done", error=None)
    if clips:
        if os.path.exists(path):
            kept = os.path.join(move.previous, layout.INDEX)
            shutil.copy2(path, kept)
            move.undo.append((kept, path))
        _save(path, index)
    return added


def _apply(data_dir, ready, plan):
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    previous = os.path.join(folder(data_dir), "previous-" + stamp)
    os.makedirs(previous, mode=0o700, exist_ok=True)
    move = _Move(data_dir, previous)
    counts = {p: 0 for p in layout.PARTS}
    base, tags = os.path.join(ready, "files"), plan.get("tags")
    try:
        for here, _, names in os.walk(base):
            for each in sorted(names):
                source = os.path.join(here, each)
                name = os.path.relpath(source, base).replace(os.sep, "/")
                part = layout.part_of(name)
                if part is None:
                    continue
                target = os.path.join(data_dir, name)
                if _exists(target):
                    if not layout.replaces(name, tags):
                        continue
                    if part == "settings" and name.endswith(".json"):
                        new = _load(source, {})
                        _save(source, checks.settle(new, _load(target, {})))
                    move.put_aside(name)
                move.put(source, name)
                counts[part] += 1
        if counts["keys"] and os.path.exists(os.path.join(previous, "accounts", "users.json")):
            # Old sign-ins belong to accounts that may be gone.
            move.put_aside("accounts/sessions.json")
        clips = plan.get("clips") if isinstance(plan.get("clips"), dict) else {}
        counts["clips_added"] = _merge_index(data_dir, move, clips)
    except BaseException:
        move.back()
        raise
    return counts, os.path.basename(previous)


def _tidy(base):
    old = sorted(n for n in os.listdir(base) if n.startswith("previous-"))
    for name in old[:-KEEP_PREVIOUS]:
        shutil.rmtree(os.path.join(base, name), ignore_errors=True)
    for name in ("new", "upload.zip"):
        path = os.path.join(base, name)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.exists(path):
            os.remove(path)


def run(data_dir):
    base = folder(data_dir)
    ready = os.path.join(base, "ready")
    try:
        if not os.path.isdir(base):
            return
        if os.path.isdir(ready):
            tries_file = os.path.join(ready, "tries.json")
            tries = _load(tries_file, {}).get("n", 0)
            plan = _load(os.path.join(ready, "plan.json"), {})
            result = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                      "made": plan.get("made"), "damaged": plan.get("damaged") or 0}
            try:
                if not plan or tries >= MAX_TRIES:
                    raise RuntimeError("it was cut short before")
                _save(tries_file, {"n": tries + 1})
                counts, previous = _apply(data_dir, ready, plan)
                result.update(ok=True, counts=counts, previous=previous)
                log.warning("backup restored: %s", counts)
            except Exception as exc:  # noqa: BLE001 - the app must start
                log.exception("the backup could not be restored")
                result.update(ok=False, problem=str(exc)[:200])
            _save(os.path.join(base, "last.json"), result)
            shutil.rmtree(ready, ignore_errors=True)
        _tidy(base)
    except Exception:  # noqa: BLE001 - the app must start
        log.exception("the restore folder could not be handled")
