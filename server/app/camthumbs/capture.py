"""Grab one still for a camera thumbnail, from either source.

Both sources feed the same writer (atomic JPEG under
data/camthumbs/ plus a metadata record), so the manual button, the
scheduled run and any future caller produce identical output:

- "live": open a short standalone live view with blinkpy and cut
  the first frame out of the MPEG-TS. Never run while the live view
  pane has a session open for any camera: Blink kills the older
  session when a new one starts, so the caller must check first.
- "latest_clip": cut the first frame of the camera's newest clip
  already in the library, no Blink session needed.

grab_live_frame() takes an injectable opener so tests can drive it
without a real camera; by default it runs on the blink loop.
"""

import asyncio
import datetime as dt
import json
import logging
import os
import subprocess
import threading

from .. import blink_client, blinkloop, camera_use, config
from ..clips import settings as clip_settings

log = logging.getLogger("blinklocal.camthumbs.capture")

THUMB_DIR = os.path.join(config.DATA_DIR, "camthumbs")
META_FILE = os.path.join(config.DATA_DIR, "camthumbs.json")
_lock = threading.Lock()
LIVE_SECONDS = 30       # a camera that has not answered by then won't


class CaptureError(Exception):
    """A thumbnail could not be grabbed; the message is user-facing."""


def thumb_path(camera_id):
    return os.path.join(THUMB_DIR, str(camera_id) + ".jpg")


def _load_meta():
    try:
        with open(META_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _record(camera_id, source):
    with _lock:
        os.makedirs(THUMB_DIR, exist_ok=True)
        meta = _load_meta()
        meta[str(camera_id)] = {
            "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "source": source,
        }
        with open(META_FILE, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2, sort_keys=True)


def meta(camera_id):
    return _load_meta().get(str(camera_id))


def has_thumb(camera_id):
    return os.path.isfile(thumb_path(camera_id))


def capture_from_clip(clip_path, out_path, ffmpeg_bin=None, runner=None):
    """First frame of a clip file, as a JPEG at out_path."""
    if not os.path.isfile(clip_path):
        raise CaptureError("clip file is not on disk yet")
    args = [ffmpeg_bin or clip_settings.FFMPEG_BIN,
            "-y", "-hide_banner", "-loglevel", "error",
            "-ss", "0", "-i", clip_path,
            "-frames:v", "1", "-q:v", "4", out_path]
    run = runner or subprocess.run
    proc = run(args, capture_output=True, timeout=60)
    if getattr(proc, "returncode", 1) != 0 or not os.path.isfile(out_path):
        raise CaptureError("ffmpeg could not cut a frame from the clip")
    return out_path


def latest_clip_record(store, camera_id, name_map):
    """The newest clip of this camera saved on this server, or None.

    Clip records key on the camera name, so match through the
    camera_id -> name map (name match is case-insensitive and
    ignores surrounding whitespace)."""
    want = (name_map or {}).get(str(camera_id), "")
    for rec in store.all_clips():  # newest first
        if rec.get("camera_id") is not None:
            if rec.get("cached") and str(rec.get("camera_id")) == str(camera_id):
                return rec
        elif rec.get("cached") and want and (rec.get("camera") or "").strip().casefold() == \
                want.strip().casefold():
            return rec
    return None


async def _grab_async(camera_id, out_path, ffmpeg_bin):
    blink = blink_client.session.blink
    if blink is None:
        raise CaptureError("not signed in to Blink")
    cam = next((c for c in blink.cameras.values()
                if str(c.camera_id) == str(camera_id)), None)
    if cam is None:
        raise CaptureError("camera not on the account")
    stream = await cam.init_livestream()
    proc = await asyncio.create_subprocess_exec(
        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
        "-analyzeduration", "0", "-probesize", "1000000",
        "-f", "mpegts", "-i", "pipe:0",
        "-frames:v", "1", "-q:v", "4", out_path,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        async with stream:
            await stream.start()
            fed = 0
            async for chunk in stream.iter_mpegts():
                if proc.returncode is not None:
                    break
                try:
                    proc.stdin.write(chunk)
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    break
                fed += len(chunk)
                if fed >= 524288:
                    break
            try:
                proc.stdin.close()
            except Exception:
                pass
            await asyncio.wait_for(proc.wait(), timeout=10)
    finally:
        if proc.returncode is None:
            proc.kill()
    if proc.returncode != 0 or not os.path.isfile(out_path):
        raise CaptureError("no frame came from the camera in time")


async def _limited(grab, seconds, stop):
    """Run the grab on the Blink loop, and end it there when it is late or
    a person opens a live view. Giving up only in the calling thread would
    leave the camera streaming."""
    task = asyncio.ensure_future(grab)
    end = asyncio.get_running_loop().time() + seconds
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.5)
            if task.done():
                break
            if stop is not None and stop():
                raise CaptureError("a live view was opened")
            if asyncio.get_running_loop().time() >= end:
                raise CaptureError("the camera did not answer in time")
        return task.result()
    except TimeoutError:
        raise CaptureError("no frame came from the camera in time") from None
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=5)


def grab_live_frame(camera_id, out_path, ffmpeg_bin=None, opener=None,
                    stop=None):
    """One JPEG from a short live view of the camera. stop() returning
    true ends it early."""
    if opener is not None:
        return opener(camera_id, out_path)
    blinkloop.run_sync(
        _limited(_grab_async(camera_id, out_path,
                             ffmpeg_bin or clip_settings.FFMPEG_BIN),
                 LIVE_SECONDS, stop),
        timeout=LIVE_SECONDS + 15)
    if not os.path.isfile(out_path):
        raise CaptureError("no frame came from the camera in time")
    return out_path


def capture(camera_id, source, store, name_map, ffmpeg_bin=None,
            live_opener=None, live_busy=None, wait=0):
    """Shared entry point: grab a thumbnail for camera_id.

    source is "live" or "latest_clip". live_busy() returning true
    blocks the live grab so a scheduled run never kills a live view
    the user is watching. wait is how many seconds to wait for another
    camera's picture to finish first. Returns the thumbnail path.
    """
    os.makedirs(THUMB_DIR, exist_ok=True)
    final = thumb_path(camera_id)
    out = final[:-4] + ".part.jpg"  # swapped in once it is complete
    if os.path.exists(out):
        os.remove(out)
    if source == "latest_clip":
        rec = latest_clip_record(store, camera_id, name_map)
        if rec is None:
            raise CaptureError("no clip for this camera in the library yet")
        capture_from_clip(store.clip_path(rec["id"]), out, ffmpeg_bin)
    elif source == "live":
        if live_busy is not None and live_busy():
            raise CaptureError("live view is open, try again when it closes")
        if not camera_use.lock.acquire(timeout=wait):
            raise CaptureError(
                "another camera is taking a picture, try again in a minute")
        try:
            grab_live_frame(camera_id, out, ffmpeg_bin, opener=live_opener,
                            stop=live_busy)
        finally:
            camera_use.lock.release()
    else:
        raise CaptureError("unknown thumbnail source: %s" % source)
    os.replace(out, final)
    _record(camera_id, source)
    return final
