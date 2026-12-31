"""The newest saved picture of a camera, at the size Apple Home asks for.

Home asks for one per camera every few seconds while it is open, so this
only ever reads files. It never wakes a camera.
"""

import collections
import datetime as dt
import logging
import os
import subprocess
import threading

from ..camthumbs import capture
from ..clips import settings as clip_settings

log = logging.getLogger("applehome.snapshots")

KEPT = 48
_lock = threading.Lock()
_made = collections.OrderedDict()


def _moment(value) -> float:
    """A saved time as unix seconds. One without a zone is local."""
    try:
        return dt.datetime.fromisoformat(str(value)).timestamp()
    except (ValueError, OverflowError):
        return 0.0


def newest(clip_store, camera_id: str, name: str) -> str | None:
    """The camera's own still or its last clip's picture, whichever is
    later. None when there is neither."""
    found = []
    if capture.has_thumb(camera_id):
        path = capture.thumb_path(camera_id)
        found.append((_moment((capture.meta(camera_id) or {}).get("updated_at"))
                      or os.path.getmtime(path), path))
    if clip_store is not None:
        for clip in clip_store.all_clips():          # newest first
            if str(clip.get("camera") or "").strip().casefold() != name.casefold():
                continue
            path = clip_store.thumb_path(clip["id"])
            if os.path.isfile(path):
                stamp = str(clip.get("timestamp") or "")
                # Clip times are UTC, with or without the zone.
                if stamp and "+" not in stamp[10:] and not stamp.endswith("Z"):
                    stamp += "+00:00"
                found.append((_moment(stamp), path))
                break
    return max(found)[1] if found else None


def resized(path: str, width: int, height: int) -> bytes | None:
    """JPEG bytes no larger than width x height, in the picture's own
    shape. The last few are kept."""
    try:
        key = (path, os.stat(path).st_mtime_ns, width, height)
    except OSError:
        return None
    with _lock:     # one at a time: Home asks for all cameras together
        if key in _made:
            _made.move_to_end(key)
            return _made[key]
        try:
            done = subprocess.run(
                [clip_settings.FFMPEG_BIN, "-hide_banner", "-loglevel", "error",
                 "-i", path, "-frames:v", "1", "-vf",
                 f"scale={width}:{height}:force_original_aspect_ratio=decrease",
                 "-q:v", "4", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("a picture could not be resized: %s", type(exc).__name__)
            return None
        if done.returncode or not done.stdout:
            log.warning("a picture could not be resized")
            return None
        _made[key] = done.stdout
        while len(_made) > KEPT:
            _made.popitem(last=False)
        return done.stdout
