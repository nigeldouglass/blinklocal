"""Settings for the clip library, from the environment.

Everything has a working default so the feature runs with no new env
vars; each can be overridden for testing or unusual setups.
"""

import os

from .. import config

# Where cached clips and thumbnails live (inside the DATA_DIR volume).
CLIPS_DIR = os.environ.get("CLIPS_DIR", os.path.join(config.DATA_DIR, "clips"))

# The JSON clip index cached in data/ (rebuilt from the sync module
# manifest on refresh).
INDEX_FILE = os.environ.get(
    "CLIPS_INDEX", os.path.join(config.DATA_DIR, "clips_index.json")
)

# Thumbnail timing: grab a frame 3 s into the clip so
# it catches the motion, not the pre-motion stillness. If the clip is
# shorter than THUMBNAIL_SHORT_SECONDS, use the midpoint instead.
THUMBNAIL_OFFSET_SECONDS = float(
    os.environ.get("THUMBNAIL_OFFSET_SECONDS", "3.0")
)
THUMBNAIL_SHORT_SECONDS = float(os.environ.get("THUMBNAIL_SHORT_SECONDS", "6.0"))

# Download worker poll interval, and the ceiling for one download.
POLL_SECONDS = float(os.environ.get("CLIPS_POLL_SECONDS", "2.0"))
DOWNLOAD_TIMEOUT_SECONDS = float(os.environ.get("CLIPS_DOWNLOAD_TIMEOUT", "600"))

# How many clips the download worker fetches at the same time.
#
# Why three, and why the ceiling is four: everything goes through the
# one blinkpy session on the one background loop (app/blinkloop.py), so
# the requests themselves are safe to overlap - an aiohttp session
# handles concurrent requests and blinkpy takes no per-download lock.
# What limits us is Blink's own cloud. prepare_download and
# download_video are answered by the sync module, which relays the clip
# video, and a burst of concurrent requests against one sync module is
# what earns 429s and stalls; a stall then runs into the download
# timeout and the clip is marked failed. Three clips at once overlaps
# the wait for the cloud copy without going near the point Blink pushes
# back, and four is the most worth trying.
#
# Set CLIPS_DOWNLOAD_CONCURRENCY (1-4) in the environment to change it.
DOWNLOAD_CONCURRENCY_MAX = 4
DOWNLOAD_CONCURRENCY_DEFAULT = 3


def download_concurrency():
    """The current limit, read live so a restart with a new env var is
    picked up. Clamped to 1 .. DOWNLOAD_CONCURRENCY_MAX."""
    try:
        n = int(os.environ.get("CLIPS_DOWNLOAD_CONCURRENCY",
                               str(DOWNLOAD_CONCURRENCY_DEFAULT)))
    except (TypeError, ValueError):
        n = DOWNLOAD_CONCURRENCY_DEFAULT
    return max(1, min(n, DOWNLOAD_CONCURRENCY_MAX))


# ffmpeg / ffprobe are in the Docker image (python:3.12-slim + ffmpeg).
FFMPEG_BIN = os.environ.get("FFMPEG_BIN", "ffmpeg")
FFPROBE_BIN = os.environ.get("FFPROBE_BIN", "ffprobe")

# The AI tagging metadata (data/ai/metadata/<clip_id>.json, written by
# the ai feature). The clips feature reads it read-only to list and
# filter by the tags present; it never writes there.
AI_METADATA_DIR = os.environ.get(
    "AI_METADATA_DIR", os.path.join(config.DATA_DIR, "ai", "metadata")
)