"""Download one clip from the sync module's USB drive.

The per-item blinkpy API is:

    ok = await item.prepare_download(blink)
    ok = await item.download_video(blink, filename)

Both are coroutines on the blink loop (loop.py). The download lands
in a .part file first and is moved into place only when complete, so
an interrupted download never leaves a half clip on disk.

This module only prepares and downloads. It never calls delete_video,
download_video_delete, format or any other destructive endpoint, and
never marks a manifest item deleted.
"""

import logging
import os

from . import loop, settings, store as store_mod

log = logging.getLogger("blink_…der")


class DownloadError(Exception):
    pass


async def _download(item, blink, dest):
    ok = await item.prepare_download(blink)
    if not ok:
        raise DownloadError("prepare_download failed")
    ok = await item.download_video(blink, dest)
    if not ok:
        raise DownloadError("download_video failed")
    return True


def download_clip(blink, item, dest_path, timeout=None):
    """Download the clip for `item` to dest_path. Returns the path.
    Raises DownloadError on failure. dest_path must be a plain
    <valid-id>.mp4, so no caller can write outside the clips dir."""
    if ".." in dest_path.replace("\\", "/").split("/"):
        raise DownloadError(f"refusing unsafe destination path: {dest_path!r}")
    base = os.path.basename(dest_path)
    if not base.endswith(".mp4") or not store_mod.is_valid_clip_id(base[:-4]):
        raise DownloadError(f"refusing unsafe destination path: {dest_path!r}")
    timeout = timeout or settings.DOWNLOAD_TIMEOUT_SECONDS
    part = dest_path + ".part"
    try:
        loop.run_sync(_download(item, blink, part), timeout=timeout)
    except DownloadError:
        _remove(part)
        raise
    except Exception as exc:
        _remove(part)
        raise DownloadError(f"download raised {type(exc).__name__}: {exc}") from exc

    if not os.path.exists(part) or os.path.getsize(part) == 0:
        _remove(part)
        raise DownloadError("download produced an empty file")
    os.replace(part, dest_path)
    log.info("downloaded clip to %s (%d bytes)", dest_path,
             os.path.getsize(dest_path))
    return dest_path


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass