"""Messages-safe share variants.

iMessage would not send the Blink MP4 as-is (29 December), so every
cached clip also gets a share variant: H.264 high profile, yuv420p
pixels, AAC audio, +faststart, the combination Apple's Messages takes
for any MP4. The variant is made at sync time by the download worker
(so pressing Share is instant), backfilled for older clips from the
Settings job, and made on demand if a clip has none yet.

The original clip file is never touched: playback, thumbnails and AI
tagging keep using <id>.mp4. The variant lives beside it as
<id>_share.mp4, so nothing that keys on the clip id breaks.
"""

from __future__ import annotations

import logging
import os
import subprocess

from . import settings

log = logging.getLogger("blinklocal.transcode")

SHARE_SUFFIX = "_share.mp4"

# iMessage attachment limits are generous; a variant far larger than
# the source is a sign something went wrong. Warn, never fail.
WARN_BYTES = 50 * 1024 * 1024
TRANSCODE_TIMEOUT = 900  # seconds; Blink clips are short


class ShareError(Exception):
    pass


def _remove_partial(path):
    try:
        os.remove(path)
    except OSError:
        pass


def make_share_variant(clip_path, out_path, timeout=TRANSCODE_TIMEOUT):
    """Re-encode clip_path into a Messages-safe MP4 at out_path.

    out_path must be the variant name of the same clip (<id>_share.mp4
    beside <id>.mp4). Returns the output size in bytes; raises
    ShareError when ffmpeg fails or produces nothing (the partial
    output is removed so a retry starts clean), and ValueError when
    the names do not describe a clip/variant pair.
    """
    clip_base = os.path.basename(clip_path)
    out_base = os.path.basename(out_path)
    if not clip_base.endswith(".mp4") or not out_base.endswith(SHARE_SUFFIX):
        raise ValueError("expected <id>.mp4 in and <id>_share.mp4 out")
    if clip_base[:-4] != out_base[:-len(SHARE_SUFFIX)]:
        raise ValueError("share variant must sit beside its clip")
    if not os.path.exists(clip_path):
        raise ShareError("clip file missing: " + clip_base)

    cmd = [
        settings.FFMPEG_BIN,
        "-i", clip_path,
        "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        "-y", out_path,
    ]
    try:
        subprocess.run(cmd, capture_output=True, text=True,
                       timeout=timeout, check=True)
    except subprocess.SubprocessError as exc:
        _remove_partial(out_path)
        raise ShareError(f"ffmpeg transcode failed: {exc}") from exc
    if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
        _remove_partial(out_path)
        raise ShareError("ffmpeg produced no share variant for " + clip_base)

    size = os.path.getsize(out_path)
    if size > WARN_BYTES:
        log.warning("share variant %s is %.1f MB; iMessage may refuse it",
                    out_base, size / 1e6)
    return size