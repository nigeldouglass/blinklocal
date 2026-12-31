"""Thumbnail pipeline: ffprobe the clip, then ffmpeg one frame out.

The thumbnail is a frame from
the clip itself. By default it comes from the part with the most
movement (motionpic.py). The other choice, also used when nothing moves,
is a set number of seconds in; for clips shorter than
THUMBNAIL_SHORT_SECONDS, the midpoint. The choice, offset and switches live in
settings_store.py (data/settings.json, changed in the app), defaulting
to the environment values in settings.py. Cached as a .jpg next to the
mp4.
"""

import json
import logging
import os
import subprocess

from . import motionpic, settings, settings_store, store as store_mod

log = logging.getLogger("blink_…ail")


class ThumbnailError(Exception):
    pass


def _remove_partial(path):
    """Delete a thumbnail ffmpeg started writing but never completed.

    ffmpeg runs with -y, so it truncates the target as soon as it
    starts: after a failure any file left there is partial or empty,
    never a good thumbnail from an earlier run.
    """
    try:
        os.remove(path)
    except OSError:
        pass


def probe_media(path):
    """ffprobe duration, width and height. Raises ThumbnailError if
    ffprobe fails or the file has no video stream."""
    cmd = [
        settings.FFPROBE_BIN, "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        path,
    ]
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, check=True
        ).stdout
        info = json.loads(out)
    except (subprocess.SubprocessError, ValueError) as exc:
        raise ThumbnailError(f"ffprobe failed: {exc}") from exc

    duration = None
    width = height = None
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video":
            try:
                duration = float(stream.get("duration") or 0) or None
            except (TypeError, ValueError):
                duration = None
            width = stream.get("width")
            height = stream.get("height")
            break
    if duration is None:
        try:
            duration = float(info.get("format", {}).get("duration")) or None
        except (TypeError, ValueError):
            duration = None
    if duration is None or not width:
        raise ThumbnailError("no usable video stream in clip")
    return {"duration": duration, "width": int(width), "height": int(height)}


def thumbnail_offset(duration):
    """The offset from the settings file, or the midpoint for clips
    shorter than ~6 s. Never zero: frame zero is the pre-motion
    stillness.

    The offset is read per call, not from a module constant, so a value
    chosen in Settings applies to the next thumbnail without a restart.
    """
    offset = settings_store.thumbnail_offset()
    short_midpoint = settings_store.short_clips_midpoint()
    if duration is not None and duration < settings.THUMBNAIL_SHORT_SECONDS \
            and short_midpoint:
        offset = max(duration / 2.0, 0.5)
    if duration:
        # No frame exists at the very end of a clip.
        offset = min(offset, max(duration - 0.2, 0))
    return round(offset, 2)


def choose_offset(clip_path, duration):
    """Where the picture comes from, by the choice made in Settings."""
    if settings_store.by_movement():
        try:
            best = motionpic.best_time(clip_path, duration)
        except Exception:       # a picture from the set time beats none
            log.exception("could not look for movement in %s",
                          os.path.basename(clip_path))
            best = None
        if best is not None:
            return best
    return thumbnail_offset(duration)


def make_thumbnail(clip_path, thumb_path, duration=None, width=None,
                   height=None):
    """Extract the thumbnail frame. Returns
    {offset, duration, width, height}. Raises ThumbnailError on any
    failure; the clip file itself is never touched. The clip file
    must be a plain <valid-id>.mp4 with a sibling <valid-id>.jpg, so
    a caller cannot smuggle a path (e.g. '../x.mp4') into ffmpeg."""
    clip_base, thumb_base = os.path.basename(clip_path), os.path.basename(thumb_path)
    if not clip_base.endswith(".mp4") or not thumb_base.endswith(".jpg"):
        raise ValueError("expected <id>.mp4 and <id>.jpg paths")
    if clip_base[:-4] != thumb_base[:-4] or not store_mod.is_valid_clip_id(clip_base[:-4]):
        raise ValueError("clip and thumbnail paths do not match a valid clip id")
    if os.path.dirname(clip_path) != os.path.dirname(thumb_path):
        raise ValueError("clip and thumbnail must live in the same directory")
    if duration is None or width is None:
        probed = probe_media(clip_path)
        duration = duration if duration is not None else probed["duration"]
        width = width if width is not None else probed["width"]
        height = height if height is not None else probed["height"]

    offset = choose_offset(clip_path, duration)
    part = thumb_path[:-4] + ".part.jpg"
    cmd = [
        settings.FFMPEG_BIN,
        "-ss", str(offset),
        "-i", clip_path,
        "-frames:v", "1",
        "-q:v", "3",
        "-y", part,
    ]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                       check=True)
    except subprocess.SubprocessError as exc:
        _remove_partial(part)
        raise ThumbnailError(f"ffmpeg failed: {exc}") from exc
    if not os.path.exists(part) or os.path.getsize(part) == 0:
        _remove_partial(part)
        raise ThumbnailError("ffmpeg produced no thumbnail")
    os.replace(part, thumb_path)  # an older picture stays until now

    log.info("thumbnail %s at %.2fs (%sx%s)", thumb_path, offset, width, height)
    return {
        "offset": offset,
        "duration": duration,
        "width": width,
        "height": height,
    }