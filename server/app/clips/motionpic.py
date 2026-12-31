"""Which moment of a clip makes the best picture: the one with the most
movement, or close to it.

The peak itself is often the worst frame: the animal is a blur, has its
back against the lens, or the camera is still adjusting to the dark. So
the busiest seconds are found with the AI feature's motion measure, and
the frames in and just after them are compared: something should be
there that is not part of the usual scene, the picture should be sharp,
and it should not be black, grey or filled by one blurred shape.
"""

from __future__ import annotations

import logging
import statistics
import subprocess

from . import settings

log = logging.getLogger("blinklocal.clips")

FPS = 2
W, H = 320, 180
STILL = 0.3       # below this not even a small animal is moving
SW, SH = W // 4, H // 4        # the size of the samples below
THERE = 0.0015    # five solid patches: less is grain or a leaf
OPENING_S = 2.5   # what set the camera off is often still there
SECONDS_TRIED = 6
SCENE_FRAMES = 15


def _frames(clip_path):
    try:
        proc = subprocess.run(
            [settings.FFMPEG_BIN, "-v", "error", "-i", clip_path, "-vf",
             f"fps={FPS},scale={W}:{H},format=gray", "-f", "rawvideo", "-"],
            capture_output=True, timeout=120)
    except (subprocess.SubprocessError, OSError):
        return []
    n = W * H
    data = proc.stdout or b""
    return [data[i:i + n] for i in range(0, len(data) - n + 1, n)]


def _sample(frame):
    """Every fourth pixel each way: plenty to see where things are."""
    return [v for y in range(0, H, 4) for v in frame[y * W:(y + 1) * W:4]]


def _sharpness(frame):
    """Mean step between pixels two apart, across and down."""
    total = count = 0
    for y in range(2, H - 2, 3):
        row = frame[y * W:(y + 1) * W]
        total += sum(abs(a - b) for a, b in zip(row[::3], row[2::3]))
        below = frame[(y + 2) * W:(y + 3) * W]
        total += sum(abs(a - b) for a, b in zip(row[::3], below[::3]))
        count += 2 * len(row[2::3])
    return total / max(1, count)


def _new_share(sample, scene):
    """How much of the picture is not the usual scene. The camera's own
    brightness changes move every pixel alike and are taken off first.
    Only solid patches count (a pixel and its neighbours above, below
    and to each side), so leaves and branches in the wind do not."""
    diff = [a - b for a, b in zip(sample, scene)]
    shift = statistics.median(diff)
    on = [abs(d - shift) > 18 for d in diff]
    solid = sum(1 for y in range(1, SH - 1)
                for i in range(y * SW + 1, (y + 1) * SW - 1)
                if on[i] and on[i - 1] and on[i + 1]
                and on[i - SW] and on[i + SW])
    return solid / len(diff)


def best_time(clip_path, duration):
    """Seconds into the clip, or None when nothing moves or the clip
    cannot be measured. The caller then uses the set time."""
    if not duration or duration < 1:
        return None
    from ..ai import service        # not at import: ai imports clips

    scores = service.measure_motion(clip_path)
    if not scores or max(scores) < STILL:
        return None
    frames = _frames(clip_path)
    if len(frames) < 3:
        return None
    small = [_sample(f) for f in frames]
    step = max(1, len(small) // SCENE_FRAMES)
    scene = [statistics.median_low(v) for v in zip(*small[::step])]

    busiest = sorted(range(len(scores)), key=lambda i: -scores[i])
    tried = set()
    for i in busiest[:SECONDS_TRIED]:
        # scores[i] is the change between second i and i + 1.
        for k in range(i * FPS, (i + 2) * FPS):
            if k < 1 or k >= len(frames) or k / FPS > duration - 0.3:
                continue            # frame 0: the camera is still waking
            tried.add(k)
    for k in range(1, min(int(OPENING_S * FPS) + 1, len(frames))):
        if k / FPS <= duration - 0.3:
            tried.add(k)
    looks = []
    for k in sorted(tried):
        s = small[k]
        mean = sum(s) / len(s)
        spread = statistics.pstdev(s)
        if mean < 12 or mean > 235 or spread < 10:        # black, white, grey
            continue
        looks.append((k, _new_share(s, scene), _sharpness(frames[k])))
    if not looks or max(l[1] for l in looks) < THERE:
        return None
    usual = statistics.median(l[2] for l in looks) or 1

    def worth(look):
        _, new, sharp = look
        there = min(1.0, (new / 0.12) ** 0.5)   # a cat far off counts too
        if new > 0.45:                          # one shape fills the view
            there *= 0.45 / new
        return (0.2 + there) * min(sharp / usual, 1.4)

    k = max(looks, key=worth)[0]
    return round(min(k / FPS, max(0.0, duration - 0.2)), 2)
