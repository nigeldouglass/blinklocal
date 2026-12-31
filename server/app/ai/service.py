"""Tagging service: send a clip (thumbnail + metadata) to the AI server
and store the result in data/ai/metadata/<clip id>.json.

Client styles, chosen by settings["mode"]:

  openai  POST {endpoint or ai_server_url}/chat/completions, OpenAI-style
          chat/completions with the thumbnail as a base64 image_url and a
          prompt asking for {"summary": ..., "tags": [{"tag": ..., "confidence": 0-100}]}.
  plain   POST {ai_server_url}/tag with JSON: camera, timestamp, clip
          metadata and the thumbnail as base64. A local server (an
          Ollama-side script, a small FastAPI shim, etc.) answers with
          {"summary": ..., "tags": [...]}. Tags below the min_tag_confidence
          setting are dropped before they are applied (30 December).
  auto    try openai, and on 404/405 retry as plain.
  mock    no server call; deterministic stub result (see report).

Only stdlib urllib is used so the module runs anywhere the app runs.
"""

import asyncio
import base64
import datetime
import functools
import glob
import json
import logging
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request

from . import learn, store

log = logging.getLogger("blinklocal.ai")

CLIPS_DIR = os.path.join(store.DATA_DIR, "clips")
METADATA_NAME = "metadata.json"

# "motion"/"movement" are never tags: every Blink
# clip is motion-triggered, so the words describe every clip. The prompt
# says so, parse_ai_response() drops them, and strip_motion_tags() cleans
# the records written before this rule existed.
MOTION_TAGS = ("motion", "movement")

# Frame sampling for full-clip tagging (reworked
# after movement was missed). The settings
# budget (store.max_frames, 2-60) says how many frames are sampled across
# the clip; motion-aware sampling weights them toward the seconds that
# actually move; the opening burst is always added on top.
FRAME_WIDTH = 640          # px; keeps a request of up to 65 frames sane
DEFAULT_MAX_FRAMES = store.MAX_FRAMES_DEFAULT
# Blink starts recording on the motion event, so the trigger is nearly
# always in the first seconds. A fixed burst of frames over the first
# OPENING_WINDOW_S is the minimum the model always sees, whatever the
# motion measurement says.
OPENING_FRAMES = 5
OPENING_WINDOW_S = 2.0
# Motion measurement pass: 1 fps, tiny grayscale frames, mean absolute
# pixel difference between consecutive frames, one score per second.
MOTION_FPS = 1
MOTION_WIDTH = 96
MOTION_HEIGHT = 54
MOTION_TIMEOUT_S = 90


class TaggingError(RuntimeError):
    """The AI server call or its response could not be used."""


class RetryableTaggingError(TaggingError):
    """A failure worth trying again: the server was busy or unloading,
    the call timed out, or the connection broke. A backfill re-queues
    these instead of failing the clip."""


class BusyError(RetryableTaggingError):
    """The server answered 409 because the model is busy or unloading
    (omlx refuses work while an unload is pending). Transient: the call
    is retried with backoff before the clip is failed."""


# Backoff for a busy 409, in seconds: first retry after 5 s, then 15 s,
# then 30 s. The retries happen inside the gate
# slot the caller already holds, so they cannot crowd the server out.
BUSY_RETRY_DELAYS_S = (5, 15, 30)

# omlx's wording for the transient 409. A genuine 409 conflict (some
# other kind) does not match and is not retried.
_BUSY_MARKERS = ("is busy", "unload is pending")


def _busy_409(status, text):
    """True when a 409 is omlx saying the model is busy/unloading."""
    return status == 409 and any(m in text.lower() for m in _BUSY_MARKERS)


# --- clip resolution ------------------------------------------------------

def resolve_clip(clip_id):
    """Find the clip file for a clip id: data/clips/<id>.mp4 or any
    <id>*.mp4 under data/clips (one level deep). Returns the path or None."""
    safe = os.path.basename(clip_id)
    direct = os.path.join(CLIPS_DIR, safe + ".mp4")
    if os.path.exists(direct):
        return direct
    for pattern in (os.path.join(CLIPS_DIR, safe + "*"),
                    os.path.join(CLIPS_DIR, "**", safe + "*")):
        hits = sorted(glob.glob(pattern, recursive=True))
        hits = [h for h in hits if os.path.isfile(h) and h.endswith(".mp4")
                and not h.endswith("_share.mp4")]
        if hits:
            return hits[0]
    return None


# --- request building ------------------------------------------------------

def _blocked(settings):
    return {str(t).strip().lower() for t in settings.get("blocked_tags") or []}


def build_prompt(clip, frame_mode="thumbnail", existing_tags=None,
                 existing_summary=None, frame_times=None, learned=None):
    """The instruction sent to the model, with the live tag vocabulary.

    `existing_tags` is for the refresh pass (backfill mode "refresh"): the
    tags already recorded for the clip, passed on so the model can check
    them against the frames and add any that are missing rather than
    starting from scratch. `existing_summary` is the one-sentence summary
    the clip already carries, also for the refresh pass: the model sees it
    and writes a better one if it can. `learned` is the note about
    corrections on this camera (learn.py): None looks it up, "" leaves it
    out, so the two can be compared on the same pictures.
    """
    if learned is None:
        learned = learn.note_for(clip)
    settings = store.load_settings()
    blocked = _blocked(settings)
    vocabulary = [t for t in settings["tag_vocabulary"] if t not in blocked]
    notes = str(settings.get("camera_notes") or "").strip()
    if frame_mode == "full_clip":
        look = ("Look at the images below, which are frames sampled across "
                "this whole motion event: a dense burst over the first two "
                "seconds (the motion that triggered the recording is "
                "nearly always there) and, for the rest, weighted toward "
                "the seconds with the most movement. Describe what happens "
                "across the whole event, not one moment. "
                "Only say a person, animal or vehicle is present when one "
                "is actually visible in a frame. Never say an animal or "
                "person has left, gone or disappeared unless a frame "
                "clearly shows them leaving, or an empty scene after they "
                "were seen: an animal sitting still can be missed between "
                "frames, and its absence from the frames is not proof it "
                "left. If presence or departure is not clear from the "
                "frames, say what you can see instead of guessing.")
        if frame_times:
            look += (" The images are in order, taken this many seconds "
                     "into the clip: "
                     + ", ".join(f"{t:g}" for t in frame_times) + ".")
    else:
        look = ("Look at the thumbnail frame "
                "and the clip metadata.")
    return (
        "You analyse security-camera motion events. "
        + (notes + " " if notes else "") + look +
        " Then answer with ONLY a JSON object of the form "
        '{"summary": "<one short sentence about what happened in this motion event>", '
        '"tags": [{"tag": "<tag>", "confidence": <integer 0-100>}]} where '
        "confidence is how sure you are that the tag is clearly visible "
        "in the frames. Example: "
        '{"summary": "A cat walks across the path.", '
        '"tags": [{"tag": "cat", "confidence": 95}]}\n'
        "Pick every tag that applies from this vocabulary: "
        + ", ".join(vocabulary) + ".\n"
        + "You may also add a tag that is not in the vocabulary, but only "
          "when none of the listed tags genuinely describes what happens "
          "in the clip and the new tag is clearly relevant. Be "
          "conservative: prefer a listed tag whenever it fits. New tags "
          "must be lowercase, 1-40 characters.\n"
        + "Confidence matters: only include a tag you can actually see and "
          "identify for certain, and give it a high confidence. Never add "
          "a tag for something the frames only suggest: a hedgehog is not "
          "a rat, a cat is not a dog. When you are not sure about a tag, "
          "leave it out rather than adding it with a low confidence.\n"
        + learned
        + "Never tag 'motion' or 'movement': every Blink clip is "
          "motion-triggered, so those words describe every clip and "
          "carry no information.\n"
        + ("Tag who or what caused the event, never the scenery, the light "
           "or the camera itself. Never use these tags: "
           + ", ".join(sorted(blocked)) + ". If nothing else is visible, "
           "return an empty list of tags.\n" if blocked else "")
        + "The tags and the summary must agree: tag every person, animal, "
          "vehicle or package the summary says is there.\n"
        + _existing_tags_note(existing_tags)
        + _existing_summary_note(existing_summary) +
        "\n\nClip metadata:\n" + json.dumps(_metadata_only(clip), indent=2)
    )


def _existing_summary_note(existing_summary):
    """The instruction about the summary the clip already carries, or ''."""
    summary = str(existing_summary or "").strip()
    if not summary:
        return ""
    return ("The clip's existing summary is: \"" + summary
            + "\". Keep that level of detail and improve it if you can: "
              "one sentence, what happens in the clip.\n")


def _existing_tags_note(existing_tags):
    """The instruction about tags the clip already carries, or ''."""
    tags = [str(t).strip() for t in (existing_tags or []) if str(t).strip()]
    if not tags:
        return ""
    return ("\nTags already recorded for this clip: " + ", ".join(tags) +
            ". Check them against the frames: keep the ones that fit, and "
            "add any that are missing. Do not invent a tag that the frames "
            "do not show. Motion is not a useful tag: every clip is "
            "motion-triggered, so drop any 'motion' or 'movement' tag "
            "from the list.\n")


def _metadata_only(clip):
    keep = {}
    for key in ("id", "camera", "timestamp", "duration_s", "size_bytes"):
        if clip.get(key) is not None:
            keep[key] = clip[key]
    try:
        # Blink's times are UTC; the model should see the time on the clock.
        when = datetime.datetime.fromisoformat(str(keep.get("timestamp")))
        if when.tzinfo:
            keep["timestamp"] = when.astimezone().isoformat(timespec="seconds")
    except ValueError:
        pass
    return keep


def _thumbnail_data_url(thumbnail_path):
    """Return a base64 data URL for the thumbnail, or '' if unavailable."""
    if thumbnail_path and os.path.exists(thumbnail_path):
        with open(thumbnail_path, "rb") as f:
            data = f.read()
        return "data:image/jpeg;base64," + base64.b64encode(data).decode()
    return ""


# --- frame sampling (full-clip mode) ---------------------------------------

def ffmpeg_bin():
    return os.environ.get("FFMPEG_BIN", "ffmpeg")


def ffprobe_bin():
    return os.environ.get("FFPROBE_BIN", "ffprobe")


def plan_frame_times(duration_s, max_frames=None):
    """Even spacing across the whole clip plus the opening burst.

    This is the fallback plan: used when the motion measurement fails or
    finds no movement (genuinely static footage), and by callers that do
    not have the clip file. `max_frames` defaults to the settings value
    (store.max_frames, capped at store.MAX_FRAMES_MAX).
    """
    if not duration_s or duration_s <= 0:
        return []
    if max_frames is None:
        max_frames = _max_frames_from_settings()
    return _dedup_times(opening_frame_times(duration_s)
                        + _even_times(duration_s, max_frames))


def _max_frames_from_settings():
    """The settings frame budget, clamped to the allowed range."""
    try:
        n = int(store.load_settings().get("max_frames",
                                          DEFAULT_MAX_FRAMES))
    except (TypeError, ValueError):
        n = DEFAULT_MAX_FRAMES
    return max(store.MAX_FRAMES_MIN,
               min(store.MAX_FRAMES_MAX, n))


def opening_frame_times(duration_s):
    """The hidden opening burst: OPENING_FRAMES across the first
    OPENING_WINDOW_S seconds (0, 0.4, 0.8, 1.2, 1.6 for a 2 s window).
    Times past the end of a short clip drop out; a clip shorter than the
    window still gets at least its first frame."""
    if not duration_s or duration_s <= 0:
        return []
    step = OPENING_WINDOW_S / OPENING_FRAMES
    times = [round(i * step, 2) for i in range(OPENING_FRAMES)]
    times = [t for t in times if t < duration_s - 0.05]
    return times or [0.0]


def _even_times(duration_s, n):
    """n frames spread evenly across the clip, avoiding both ends."""
    if n <= 0:
        return []
    if n == 1:
        return [round(duration_s / 2, 2)]
    return [round(duration_s * (i + 0.5) / n, 2) for i in range(n)]


def _dedup_times(times, gap=0.2):
    """Sort, drop times closer than `gap` to the one kept before."""
    out = []
    for t in sorted(times):
        if not out or t - out[-1] >= gap:
            out.append(t)
    return [t for t in out if t >= 0]


def measure_motion(clip_path):
    """One score per second: how much the picture changed during it.

    Decodes the clip at 1 fps into tiny grayscale frames and takes the
    mean absolute pixel difference between consecutive frames. Night-vision
    sensor noise never sits at zero, so the caller compares each score
    against the clip's own median rather than against a fixed threshold.
    Returns None when ffmpeg cannot be run or produced nothing usable;
    the caller then falls back to even spacing.
    """
    try:
        proc = subprocess.run(
            [ffmpeg_bin(), "-v", "error", "-i", clip_path,
             "-vf", f"fps={MOTION_FPS},scale={MOTION_WIDTH}:{MOTION_HEIGHT},"
                    f"format=gray",
             "-f", "rawvideo", "-"],
            capture_output=True, timeout=MOTION_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError):
        return None
    data = proc.stdout or b""
    npix = MOTION_WIDTH * MOTION_HEIGHT
    if proc.returncode != 0 or len(data) < 2 * npix:
        return None
    scores = []
    for i in range(npix, len(data) - npix + 1, npix):
        prev = data[i - npix:i]
        cur = data[i:i + npix]
        scores.append(sum(abs(a - b) for a, b in zip(prev, cur)) / npix)
    return scores


def sample_frame_times(clip_path, duration_s, max_frames=None):
    """Motion-aware frame times for one clip.

    The opening burst always goes in. The rest of the budget is weighted
    toward the seconds that move: an active second gets up to two frames,
    a quiet second one, so the model still sees the whole scene. A second
    counts as active when it changes several times the clip's own noise
    floor (with an absolute floor so clean static footage stays static).
    When the measurement fails or finds no movement, even spacing across
    the clip is the fallback. Returns a sorted list of seconds.
    """
    if not duration_s or duration_s <= 0:
        return []
    if max_frames is None:
        max_frames = _max_frames_from_settings()
    max_frames = max(store.MAX_FRAMES_MIN,
                     min(store.MAX_FRAMES_MAX, max_frames))
    burst = opening_frame_times(duration_s)
    scores = measure_motion(clip_path)
    if not scores:
        return _dedup_times(burst + _even_times(duration_s, max_frames))
    floor = max(3.0 * statistics.median(scores), 1.0)
    active = [i for i, s in enumerate(scores) if s >= floor]
    if not active:
        return _dedup_times(burst + _even_times(duration_s, max_frames))
    active_set = set(active)
    per_active = []
    quiet = []
    for i in range(len(scores)):
        if i + 0.5 >= duration_s:
            continue
        if i in active_set:
            times = [i + 0.5]
            if i + 0.2 >= 0 and i + 0.2 < duration_s:
                times.append(i + 0.2)
            per_active.append(times)
        else:
            quiet.append(i + 0.5)
    # Trim to the budget: drop the extra frame of each active second
    # first, then thin the quiet seconds evenly. Only when there are
    # more active seconds than the budget are active seconds dropped,
    # earliest first.
    if sum(len(t) for t in per_active) + len(quiet) > max_frames:
        per_active = [t[:1] for t in per_active]
    if sum(len(t) for t in per_active) + len(quiet) > max_frames:
        keep = max(0, max_frames - sum(len(t) for t in per_active))
        if keep <= 0:
            per_active = per_active[:max_frames]
            quiet = []
        elif quiet:
            stride = len(quiet) / keep
            quiet = [quiet[int(k * stride)] for k in range(keep)]
    times = list(burst)
    for group in per_active:
        times.extend(group)
    times.extend(quiet)
    return _dedup_times(times)


def extract_frame_images(clip_path, times):
    """Extract the frames at the given times, one ffmpeg pass each.

    Returns a list of (seconds, data_url); seconds with no readable frame
    are skipped. Raises TaggingError when ffmpeg is missing or produced
    nothing at all: the caller must not silently fall back to the
    thumbnail in full-clip mode.
    """
    if not times:
        raise TaggingError(f"No frame times for clip {clip_path}")
    if shutil.which(ffmpeg_bin()) is None:
        raise TaggingError("ffmpeg not found; cannot do full-clip tagging")
    data_urls = []
    with tempfile.TemporaryDirectory(prefix="ai-frames-") as tmp:
        for i, t in enumerate(times):
            out = os.path.join(tmp, f"frame-{i:02d}.jpg")
            cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error",
                   "-ss", f"{t:.2f}", "-i", clip_path,
                   "-frames:v", "1", "-vf", f"scale={FRAME_WIDTH}:-2",
                   "-q:v", "4", "-y", out]
            try:
                subprocess.run(cmd, capture_output=True, text=True,
                               timeout=30, check=False)
                with open(out, "rb") as fh:
                    data = fh.read()
            except OSError:
                data = b""
            except subprocess.TimeoutExpired:
                log.warning("ffmpeg frame sample timed out at %.1fs", t)
                data = b""
            if data:
                data_urls.append((round(t, 1),
                                  "data:image/jpeg;base64,"
                                  + base64.b64encode(data).decode()))
    if not data_urls:
        raise TaggingError(f"ffmpeg produced no frames for clip {clip_path}")
    return data_urls


def extract_frames(clip_path, duration_s=None):
    """Sample frames across the clip and extract them.

    The frame times come from sample_frame_times (motion-aware with the
    opening burst, even spacing as the fallback). Returns a list of
    (seconds, data_url).
    """
    times = sample_frame_times(clip_path, duration_s)
    if not times:
        probe = _probe_duration(clip_path)
        times = plan_frame_times(probe)
    if not times:
        raise TaggingError(
            f"Cannot sample frames: no duration for clip {clip_path}")
    return extract_frame_images(clip_path, times)


def _probe_duration(clip_path):
    """Duration in seconds via ffprobe, or None."""
    try:
        out = subprocess.run(
            [ffprobe_bin(), "-v", "error", "-show_entries",
             "format=duration", "-of", "json", clip_path],
            capture_output=True, text=True, timeout=15, check=False)
        return float(json.loads(out.stdout).get("format", {}).get("duration"))
    except (OSError, ValueError, subprocess.SubprocessError, TypeError):
        return None


# --- response parsing ------------------------------------------------------

# --- getting the JSON out of a model answer --------------------------------
#
# The oMLX model occasionally returns malformed JSON: a code fence it
# forgot to close, prose before or after the object, a trailing comma, or
# a response cut off mid-sentence ("Invalid JSON ... line 4 column 1"). parse_ai_response
# below copes with those; tag_clip() retries the model call once before
# giving up on a clip.

def _strip_fences(text):
    """Remove Markdown code fences, keeping what is between them."""
    return re.sub(r"```[a-zA-Z0-9_-]*\s*\n?", "", text)


def _extract_json_block(text):
    """The first balanced {...} object in text, or the truncated remainder
    from the first { when the answer stops mid-object.

    Braces inside strings and escaped quotes are skipped, so prose after
    the object (however many braces it holds) is never part of it. The
    old greedy \\{.*\\} match swallowed everything up to the last } in
    the answer, which is how commentary after the JSON landed inside the
    block and broke the parse."""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return text[start:]        # truncated tail: hand it over for repair


def _json_candidates(block):
    """Parse attempts for one JSON block, most faithful first:
    the block itself, without trailing commas, and with an unterminated
    string or missing closers repaired."""
    seen = []

    def offer(candidate):
        candidate = candidate.strip()
        if candidate not in seen:
            seen.append(candidate)

    offer(block)
    no_comma = re.sub(r",\s*([}\]])", r"\1", block)
    offer(no_comma)
    # close what is left open: an unterminated string first, then the
    # brackets, innermost last
    stack = []
    in_str = False
    esc = False
    for ch in no_comma:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]" and stack:
            stack.pop()
    closed = (no_comma + '"') if in_str else no_comma
    closed += "".join("}" if o == "{" else "]" for o in reversed(stack))
    offer(closed)
    offer(re.sub(r",\s*([}\]])", r"\1", closed))
    return seen


def _tag_entry(item):
    """One entry of the model's tag list as (tag, confidence) or None.

    The prompt asks for {"tag": ..., "confidence": <0-100>} (30
    December: the model tagged hedgehogs as "hedgehog" and "rat" and
    cats as "cat" and "dog"). Bare strings, the older shape, carry no
    confidence and count as certain (100) so nothing that used to be
    applied is dropped. Confidence given as a 0-1 fraction is read as a
    percentage. Anything not recognisable as a tag is dropped."""
    if isinstance(item, str):
        tag = item.strip().lower()[:40]
        return (tag, 100.0) if tag else None
    if isinstance(item, dict):
        raw = item.get("tag") or item.get("name") or ""
        tag = str(raw).strip().lower()[:40]
        if not tag:
            return None
        conf = item.get("confidence", item.get("score"))
        try:
            conf = float(conf)
        except (TypeError, ValueError):
            conf = 100.0            # no confidence given: treat as certain
        if 0 <= conf <= 1:
            conf *= 100
        return (tag, max(0.0, min(100.0, conf)))
    return None


def parse_ai_response(text, vocabulary=None, min_confidence=None):
    """Pull {"summary", "tags"} out of a model's answer.

    The model often wraps JSON in prose or code fences, leaves a trailing
    comma or stops mid-answer; _extract_json_block and _json_candidates
    cope with that before the tags below are read.

    Tags are NOT filtered to the vocabulary (open vocabulary, 29
    December): tags the model added beyond the list come back too, and
    tag_clip() applies them and appends them to the stored vocabulary.
    `vocabulary` is accepted for backwards compatibility and ignored.

    'motion' and 'movement' are dropped whatever the model says (29
    December): every clip is motion-triggered, so the tags carry no
    information. The prompt says so too; this is the belt to its
    braces.

    Confidence (30 December): tags the model rates below min_confidence
    (default: the min_tag_confidence setting, 70) are dropped and never
    applied, so "hedgehog and rat" guesses stay off the clip. The model's
    own order is kept, most-confident tags first is left to the model.
    Bare string tags (older prompts) carry no confidence and all pass."""
    if not text:
        raise TaggingError("Empty response from AI server")
    if min_confidence is None:
        try:
            min_confidence = float(store.load_settings().get(
                "min_tag_confidence",
                store.MIN_TAG_CONFIDENCE_DEFAULT))
        except (TypeError, ValueError):
            min_confidence = float(store.MIN_TAG_CONFIDENCE_DEFAULT)
    blocked = _blocked(store.load_settings())
    block = _extract_json_block(_strip_fences(text))
    if block is None:
        raise TaggingError(f"No JSON object in AI response: {text[:200]!r}")
    data = None
    last_exc = None
    for candidate in _json_candidates(block):
        try:
            data = json.loads(candidate)
            break
        except json.JSONDecodeError as exc:
            last_exc = exc
    if not isinstance(data, dict):
        raise TaggingError(f"Invalid JSON in AI response: {last_exc}")
    summary = str(data.get("summary", "")).strip()
    tags_in = data.get("tags", [])
    if not isinstance(tags_in, list):
        tags_in = [tags_in]
    tags, dropped = [], []
    for item in tags_in:
        entry = _tag_entry(item)
        if entry is None:
            continue
        tag, conf = entry
        if (len(tag) > 40 or tag in MOTION_TAGS or tag in blocked
                or tag in tags):
            continue
        if conf < min_confidence:
            dropped.append((tag, conf))
            continue
        tags.append(tag)
    if dropped:
        log.info("dropped %d tag(s) under %g%% confidence: %s",
                 len(dropped), min_confidence,
                 ", ".join(f"{t} ({c:.0f}%)" for t, c in dropped))
    return summary, tags


# --- HTTP ------------------------------------------------------------------

def _post_json(url, payload, api_key="", timeout=60):
    """POST JSON, return (status, body_text). Raises for network errors.

    Defence in depth: refuse non-local destinations here too, so a
    public URL already stored in settings.json (e.g. written before
    this check existed) cannot leak clip data."""
    try:
        store.validate_local_url(url, "AI server URL")
    except store.SettingsError as exc:
        raise TaggingError(str(exc))
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        # Redirects are refused: the address was checked, the next one isn't.
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace")
    except (urllib.error.URLError, OSError) as exc:
        raise RetryableTaggingError(
            f"Could not reach AI server at {url}: {exc}")


def _openai_url(base):
    """Normalise a server URL to an OpenAI-style chat/completions URL."""
    base = base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def _call_openai(server_url, model_entry, clip, thumbnail_path, settings,
                 frame_mode="thumbnail", frames=None, existing_tags=None,
                 existing_summary=None):
    model_name = model_entry["name"] if model_entry else "default"
    if frames:
        images = [{"type": "image_url", "image_url": {"url": url}}
                  for _t, url in frames]
    else:
        images = [{"type": "image_url",
                   "image_url": {"url": _thumbnail_data_url(thumbnail_path)}}]
    content = [{"type": "text",
                "text": build_prompt(clip, frame_mode, existing_tags,
                                     existing_summary,
                                     [t for t, _u in frames or []])}] + images
    if store.online_service(model_entry):
        return call_online(model_entry, content, settings.get("timeout_s", 60))
    endpoint = _openai_url((model_entry or {}).get("endpoint") or server_url)
    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0.2,
    }
    api_key = store.lookup_api_key((model_entry or {}).get("api_key_env_ref", ""))
    status, text = _post_json(endpoint, payload, api_key,
                              settings.get("timeout_s", 60))
    if status != 200:
        message = f"AI server returned {status}: {text[:200]!r}"
        if _busy_409(status, text):
            raise BusyError(message)
        raise TaggingError(message)
    try:
        data = json.loads(text)
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):  # some servers split text/image parts
            content = "".join(p.get("text", "") for p in content
                              if isinstance(p, dict))
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise TaggingError(f"Unreadable chat/completions response: {exc}")
    return content


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None                 # the key goes to the listed address only


def call_online(model, content, timeout=60):
    """Ask a model at an online service; returns the text it wrote.

    content is a list of OpenAI-style parts (text and image_url). The
    address comes from store.ONLINE_SERVICES, never from settings."""
    svc = store.online_service(model)
    key = store.lookup_api_key(model.get("api_key_env_ref", ""))
    if not key:
        raise TaggingError(f"No API key is saved for {svc['label']}")
    headers = {"Content-Type": "application/json",
               "User-Agent": "blinklocal"}
    payload = {"model": model["name"]}
    if svc["api"] == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        payload["max_tokens"] = 8000
        parts = [p if p["type"] == "text" else _anthropic_image(p)
                 for p in content]
    else:
        headers["Authorization"] = "Bearer " + key
        parts = content
    payload["messages"] = [{"role": "user", "content": parts}]
    req = urllib.request.Request(svc["url"], data=json.dumps(payload).encode(),
                                 headers=headers, method="POST")
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode(errors="replace"))
    except urllib.error.HTTPError as exc:
        text = exc.read().decode(errors="replace")
        if exc.code in (401, 403):
            raise TaggingError(f"{svc['label']} refused the API key")
        kind = RetryableTaggingError if exc.code == 429 or exc.code >= 500 \
            else TaggingError
        error = kind(f"{svc['label']} answered {exc.code}: {_error_text(text)}")
        error.status = exc.code
        raise error
    except (urllib.error.URLError, OSError) as exc:
        raise RetryableTaggingError(f"Could not reach {svc['label']}: {exc}")
    except ValueError as exc:
        raise TaggingError(f"Unreadable answer from {svc['label']}: {exc}")
    try:
        answer = data["content"] if svc["api"] == "anthropic" \
            else data["choices"][0]["message"]["content"]
        if isinstance(answer, list):
            answer = "".join(p.get("text") or "" for p in answer
                             if isinstance(p, dict))
    except (KeyError, IndexError, TypeError):
        answer = ""
    if not answer:
        raise TaggingError(f"{svc['label']} sent no answer")
    return answer


def _anthropic_image(part):
    head, data = part["image_url"]["url"].split(",", 1)
    return {"type": "image", "source": {
        "type": "base64", "media_type": head[5:].split(";")[0],
        "data": data}}


def _error_text(text):
    """The message inside a service's error answer."""
    try:
        data = json.loads(text)
        if isinstance(data, list):
            data = data[0]
        return str(data["error"]["message"])[:200]
    except (ValueError, KeyError, IndexError, TypeError):
        return text[:200]


def _call_plain(server_url, model_entry, clip, thumbnail_path, settings,
                frame_mode="thumbnail", frames=None, existing_tags=None,
                existing_summary=None):
    base = server_url.rstrip("/")
    payload = {
        "clip": _metadata_only(clip),
        "thumbnail_base64": _thumbnail_data_url(thumbnail_path),
        "frames_base64": [url for _t, url in (frames or [])],
        # the refresh pass: tags already on the clip, for the server to
        # weigh up against the frames (build_prompt says the same in text
        # for the OpenAI-style clients).
        "existing_tags": [str(t) for t in (existing_tags or [])],
        # likewise the summary the clip already carries: the server can
        # improve it (empty string on a first tagging).
        "existing_summary": str(existing_summary or "").strip(),
        "vocabulary": store.load_settings()["tag_vocabulary"],
        "model": (model_entry or {}).get("name", ""),
    }
    learned = learn.note_for(clip)
    if learned:
        payload["corrections"] = learned
    api_key = store.lookup_api_key((model_entry or {}).get("api_key_env_ref", ""))
    status, text = _post_json(base + "/tag", payload, api_key,
                              settings.get("timeout_s", 60))
    if status != 200:
        message = f"AI server returned {status}: {text[:200]!r}"
        if _busy_409(status, text):
            raise BusyError(message)
        raise TaggingError(message)
    try:
        data = json.loads(text)
        return json.dumps({"summary": data.get("summary", ""),
                           "tags": data.get("tags", [])})
    except json.JSONDecodeError as exc:
        raise TaggingError(f"Invalid JSON from AI server: {exc}")


def _mock_result(clip):
    """Deterministic stand-in result so the flow works without an AI server.
    The extra tag is picked from the camera name so the demo has something
    to show. 'motion' is never returned: every clip is motion-triggered
    (29 December), so the tag carries no information."""
    camera = str(clip.get("camera", "")).lower()
    tags = []
    if "pet" in camera or "yard" in camera or "garden" in camera:
        tags.append("pet")
    elif "front" in camera or "door" in camera:
        tags.append("person")
    elif camera:
        # last resort for the demo: the camera's first word as a tag
        # ("Porch" -> "porch"), so mock tagging still has something to show
        words = [w for w in re.split(r"\W+", camera) if w]
        if words:
            tags.append(words[0])
    summary = (f"Motion event on {clip.get('camera') or 'unknown camera'} "
               "(mock tagging; no AI server called)")
    return "MOCK", (summary, tags)


# --- clip records (registry) and tag suggestions ---------------------------
# Every clip has one record in data/ai/metadata/<clip_id>.json. It keeps
# the applied tags, the summary, and tag suggestions the AI offers whose
# status is pending, accepted or dismissed.

def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _record_path(clip_id):
    return os.path.join(store.AI_DIR, "metadata", f"{clip_id}.json")


def is_tagged(clip_id):
    """True when the AI has looked at the clip, even if it found nothing
    to tag, or when someone has tagged it by hand."""
    record = get_record(clip_id) or {}
    return bool(record.get("tags") or record.get("tagged_at"))


def get_record(clip_id):
    """The stored record for a clip, or None if it was never tagged."""
    try:
        with open(_record_path(clip_id)) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


# Clips deleted while the AI may still be looking at them: id -> a check
# that is True while the clip is still deleted.
_forgotten = {}


def forget_clip(clip_id, still_gone):
    """Delete a clip's record. An answer that arrives later is dropped,
    unless the clip has come back by then."""
    with _record_lock:
        _forgotten[str(clip_id)] = still_gone
        try:
            os.remove(_record_path(clip_id))
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("clip %s: its tags could not be deleted: %s",
                        clip_id, exc)


def _save_record(record):
    still_gone = _forgotten.get(str(record["clip_id"]))
    if still_gone is not None:
        if still_gone():
            raise TaggingError("This clip has been deleted from this server")
        _forgotten.pop(str(record["clip_id"]), None)
    path = _record_path(record["clip_id"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(record, f, indent=2)
    os.replace(tmp, path)


# Held while a record is read, changed and written back, so a tag added by
# hand is not lost when the AI finishes the same clip.
_record_lock = threading.RLock()


def _one_at_a_time(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _record_lock:
            return fn(*args, **kwargs)
    return wrapper


@_one_at_a_time
def _apply_ai_result(clip, summary, model_tags, model_used, mode,
                     replace=False):
    """Merge an AI result into the clip's record.

    Tags are auto-applied: each tag the
    model returns is added to the applied tags straight away, marked "ai"
    in tag_origins, and recorded as an accepted suggestion so the history
    keeps what the model offered. Tags already applied keep their origin
    (a tag the user added stays "user"); dismissed tags are remembered and
    never applied again; pending suggestions from earlier runs are
    accepted now that tagging applies its own tags.

    replace (starting again on a clip) first takes off the AI's own tags,
    so the ones it no longer finds go. Tags a person added or removed
    are left as they are.
    """
    record = get_record(clip["id"]) or {
        "clip_id": clip["id"],
        "id": clip["id"],
        "camera": clip.get("camera"),
        "timestamp": clip.get("timestamp"),
        "tags": [],
        "suggestions": [],
        "tag_origins": {},
    }
    applied = list(record.get("tags", []))
    origins = {str(k).strip().lower(): str(v)
               for k, v in (record.get("tag_origins") or {}).items()}
    # records written before origins existed: every applied tag came from
    # the tagger, so they count as AI's (keeps the current dashed look)
    for t in applied:
        origins.setdefault(str(t).strip().lower(), "ai")
    suggestions = record.get("suggestions", [])
    if replace:
        old = {str(t).strip().lower() for t in applied
               if origins[str(t).strip().lower()] != "user"}
        applied = [t for t in applied if str(t).strip().lower() not in old]
        for low in old:
            origins.pop(low)
        suggestions = [s for s in suggestions if s["tag"].lower() not in old
                       and s["status"] != "pending"]
    by_tag = {s["tag"].lower(): s for s in suggestions}
    now = _now()

    for tag in model_tags:
        low = tag.lower()
        if any(s["tag"].lower() == low and s["status"] == "dismissed"
               for s in suggestions):
            continue                        # the user dismissed it before
        entry = by_tag.get(low)
        offer = False
        if entry is None:
            entry = {"tag": tag, "status": "accepted", "model": model_used,
                     "offered_at": now, "decided_at": now}
            suggestions.append(entry)
            by_tag[low] = entry
            offer = True
        elif entry["status"] == "pending":
            entry["status"] = "accepted"    # offered before this change
            entry["decided_at"] = now
            offer = True
        # an accepted entry whose tag is not applied means the user
        # removed it: never put it back on a re-tag
        if offer and tag not in applied:
            applied.append(tag)
            origins[low] = "ai"

    record.update({
        "camera": clip.get("camera") or record.get("camera"),
        "timestamp": clip.get("timestamp") or record.get("timestamp"),
        "summary": summary,
        "tags": applied,
        "tag_origins": origins,
        "suggestions": suggestions,
        "model": model_used,
        "mode": mode,
        "tagged_at": now,
    })
    _save_record(record)
    return record


@_one_at_a_time
def _decide(clip_id, tag, decision):
    record = get_record(clip_id)
    if not record:
        raise TaggingError(f"Clip '{clip_id}' has no tagging record")
    wanted = tag.strip().lower()
    entry = next((s for s in record.get("suggestions", [])
                  if s["tag"].lower() == wanted), None)
    if entry is None:
        raise TaggingError(f"No suggestion '{tag}' for clip '{clip_id}'")
    if entry["status"] != "pending":
        raise TaggingError(f"Suggestion '{tag}' is already "
                           f"{entry['status']}")
    entry["status"] = decision
    entry["decided_at"] = _now()
    if decision == "accepted" and entry["tag"] not in record.get("tags", []):
        record.setdefault("tags", []).append(entry["tag"])
        origins = record.get("tag_origins") or {}
        origins.setdefault(wanted, "ai")    # an accepted suggestion is the AI's
        record["tag_origins"] = origins
    _save_record(record)
    return record


def accept_suggestion(clip_id, tag):
    """Accept a pending suggestion: the tag becomes an applied tag."""
    return _decide(clip_id, tag, "accepted")


def dismiss_suggestion(clip_id, tag):
    """Dismiss a pending suggestion; it is not offered again."""
    return _decide(clip_id, tag, "dismissed")


def list_suggestions(clip_id, status=None):
    record = get_record(clip_id)
    if not record:
        raise TaggingError(f"Clip '{clip_id}' has no tagging record")
    items = record.get("suggestions", [])
    if status:
        items = [s for s in items if s["status"] == status.lower()]
    return {"clip_id": clip_id, "tags": record.get("tags", []),
            "suggestions": items}


# --- tags set by the user ---------------------------------------------------
# Tags the user adds on the clip detail page. They live in the same
# record as the AI's tags, marked "user" in tag_origins so the UI can
# draw them solid while the AI's stay dashed.

@_one_at_a_time
def add_clip_tag(clip_id, tag):
    """Add a tag the user set on the clip (origin "user").

    Creates the record when the clip was never tagged. A tag the AI
    already applied keeps its "ai" origin; adding it again is a no-op."""
    wanted = str(tag).strip().lower()
    if not wanted:
        raise TaggingError("Tag must not be empty")
    if len(wanted) > 40:
        raise TaggingError("Tag is too long (40 characters max)")
    record = get_record(clip_id)
    if record is None:
        record = {"clip_id": clip_id, "id": clip_id,
                  "tags": [], "suggestions": [], "tag_origins": {}}
    applied = list(record.get("tags", []))
    origins = {str(k).strip().lower(): str(v)
               for k, v in (record.get("tag_origins") or {}).items()}
    if wanted not in applied:
        applied.append(wanted)
        learn.note_added(record, wanted, _now())
    origins.setdefault(wanted, "user")
    record["tags"] = applied
    record["tag_origins"] = origins
    _save_record(record)
    return record


@_one_at_a_time
def remove_clip_tag(clip_id, tag):
    """Remove a tag from the clip's applied tags, whatever its origin.

    The suggestion entry (if any) stays, so a re-tag does not put a tag
    the user removed back on the clip."""
    wanted = str(tag).strip().lower()
    record = get_record(clip_id)
    if not record:
        raise TaggingError(f"Clip '{clip_id}' has no tagging record")
    tags = record.get("tags", [])
    kept = [t for t in tags if str(t).strip().lower() != wanted]
    if len(kept) == len(tags):
        raise TaggingError(f"Clip '{clip_id}' has no tag '{tag}'")
    origins = record.get("tag_origins") or {}
    learn.note_removed(record, wanted, origins.pop(wanted, "ai"), _now())
    record["tags"] = kept
    record["tag_origins"] = origins
    _save_record(record)
    return record


def _strip_motion_from_record(record):
    """Drop AI-origin 'motion'/'movement' from one record dict in place.

    A tag with no recorded origin came from the tagger (records written
    before origins existed) and is removed; a tag the user set is kept.
    Suggestion entries for the dropped tags go too. Returns
    (changed, tags_removed)."""
    tags = record.get("tags", [])
    origins = record.get("tag_origins") or {}
    kept = []
    removed = 0
    for t in tags:
        low = str(t).strip().lower()
        if low in MOTION_TAGS and origins.get(low) != "user":
            removed += 1
            continue
        kept.append(t)
    changed = removed > 0
    if changed:
        record["tags"] = kept
        for m in MOTION_TAGS:
            origins.pop(m, None)
        record["tag_origins"] = origins
    sugg = record.get("suggestions", [])
    kept_s = [s for s in sugg
              if str(s.get("tag", "")).strip().lower() not in MOTION_TAGS]
    if len(kept_s) != len(sugg):
        record["suggestions"] = kept_s
        changed = True
    return changed, removed


def strip_motion_tags():
    """One-off migration: 'motion' is not a tag.

    Walks the tagging records in data/ai/metadata plus the metadata.json
    copies next to clips, removes AI-origin 'motion'/'movement' tags (and
    legacy no-origin ones) with their suggestion entries, and rewrites
    only the files that change. User-set 'motion' tags stay. Returns
    {"records": n, "tags_removed": n}."""
    paths = []
    reg_dir = os.path.join(store.AI_DIR, "metadata")
    if os.path.isdir(reg_dir):
        for name in os.listdir(reg_dir):
            if name.endswith(".json") and name != METADATA_NAME:
                paths.append(os.path.join(reg_dir, name))
    for root, _dirs, files in os.walk(CLIPS_DIR):
        for name in files:
            if name == METADATA_NAME:
                paths.append(os.path.join(root, name))
    records = 0
    removed = 0
    for path in paths:
        try:
            with open(path) as f:
                record = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(record, dict):
            continue
        changed, n = _strip_motion_from_record(record)
        if not changed:
            continue
        removed += n
        records += 1
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(record, f, indent=2)
        os.replace(tmp, path)
    return {"records": records, "tags_removed": removed}


# --- public entry point ----------------------------------------------------

def _mock_asked_for():
    return os.environ.get("AI_MOCK", "").strip().lower() in ("1", "true", "yes")


def effective_mode(settings=None):
    """Resolve the mode actually used: settings, plus the AI_MOCK env var."""
    settings = settings or store.load_settings()
    if _mock_asked_for():
        return "mock"
    mode = settings.get("mode", "auto")
    if mode != "mock" and store.online_service(store.resolve_model(settings)):
        return "openai"
    if mode in ("auto", "openai", "plain") and not (
            settings.get("ai_server_url")
            or (store.resolve_model(settings) or {}).get("endpoint")):
        return "mock"          # nothing configured: dry-run instead of failing
    return mode


def is_set_up(settings=None):
    """Whether there is an AI to ask. Without one the mock mode would only
    make tags up. AI_MOCK=1 asks for exactly that, so it counts."""
    return effective_mode(settings) != "mock" or _mock_asked_for()


def tag_clip(clip, thumbnail_path=None, force_mock=False, frame_mode=None,
             existing_tags=None, existing_summary=None, replace=False):
    """Tag one clip and store its record. replace takes off the AI's
    earlier tags first (backfill mode "redo").

    `existing_tags` is the list of tags the clip already carries. Only the
    refresh pass (backfill mode "refresh") sends it: the model is asked to
    check them and add any that are missing. `existing_summary` is the
    one-sentence summary the clip already carries, likewise only for the
    refresh pass: the model sees it and writes a better one if it can.
    Tags are auto-applied (29 December decision); nothing already applied
    is removed here, a tag the user dismissed or removed stays dismissed
    or removed.

    `clip` is a dict: id, camera, timestamp, plus optional duration_s,
    size_bytes. If thumbnail_path is None the gallery thumbnail next to
    the clip (<clip without .mp4>.jpg) is used. frame_mode overrides the
    setting: "thumbnail" (default, fast) or "full_clip" (frames sampled
    across the clip; needs the clip cached, and says so if not).
    The AI's tags are applied to the clip with origin "ai"; returns the
    record.
    """
    settings = store.load_settings()
    mode = "mock" if force_mock else effective_mode(settings)
    if frame_mode not in ("thumbnail", "full_clip"):
        frame_mode = settings.get("frame_mode", "thumbnail")

    clip_id = clip.get("id") or os.path.basename(str(clip.get("clip_path", "unknown")))
    clip_path = clip.get("clip_path") or resolve_clip(clip_id)
    if not clip_path:
        if frame_mode == "full_clip":
            # Full-clip tagging needs the clip on disk; say so rather
            # than silently falling back to a thumbnail.
            raise TaggingError(
                f"Clip '{clip_id}' is not cached on this server; "
                "full-clip tagging needs the clip downloaded first")
        # the clip is not on disk yet (not downloaded); tag from the
        # metadata alone, the record still stores its suggestions
        log.warning("clip '%s' not found under %s; tagging without the file",
                    clip_id, CLIPS_DIR)
    clip = dict(clip, id=clip_id, clip_path=clip_path)

    if thumbnail_path is None and clip_path:
        candidate = os.path.splitext(clip_path)[0] + ".jpg"
        thumbnail_path = candidate if os.path.exists(candidate) else None

    frames = None
    sampled = 0
    if frame_mode == "full_clip":
        duration = clip.get("duration_s")
        limit = None
        if mode != "mock" and store.online_service(store.resolve_model(settings)):
            limit = min(store.ONLINE_MAX_FRAMES, _max_frames_from_settings())
        times = sample_frame_times(clip_path, duration, limit)
        if not times:
            probed = _probe_duration(clip_path)
            times = plan_frame_times(probed, limit)
        frames = extract_frame_images(clip_path, times)
        sampled = len(times)
        log.info("clip %s: sampled %d frame(s) for full-clip tagging",
                 clip_id, len(frames))

    # tags the model is told about: only when the caller sends them (the
    # refresh pass), so a first-time tag never carries a stale list.
    prior = [str(t) for t in (existing_tags or [])]
    prior_summary = str(existing_summary or "").strip()

    def _request():
        """One model call; returns (model_used, raw answer text)."""
        model_entry = store.resolve_model(settings)
        name = (model_entry or {}).get(
            "name",
            settings.get("ai_server_url") if mode == "plain" else "default")
        if mode == "plain":
            raw = _call_plain(settings["ai_server_url"], model_entry, clip,
                              thumbnail_path, settings, frame_mode, frames,
                              prior, prior_summary)
        elif mode == "openai":
            raw = _call_openai(settings["ai_server_url"], model_entry, clip,
                               thumbnail_path, settings, frame_mode, frames,
                               prior, prior_summary)
        else:  # auto: OpenAI-style first, plain HTTP fallback on 404/405
            try:
                raw = _call_openai(settings["ai_server_url"], model_entry,
                                   clip, thumbnail_path, settings, frame_mode,
                                   frames, prior, prior_summary)
            except TaggingError as exc:
                if "returned 404" in str(exc) or "returned 405" in str(exc):
                    raw = _call_plain(settings["ai_server_url"], model_entry,
                                      clip, thumbnail_path, settings,
                                      frame_mode, frames, prior, prior_summary)
                else:
                    raise
        return name, raw

    def _request_busy_retry():
        """One model call, retried on omlx's transient 409 busy with
        backoff (BUSY_RETRY_DELAYS_S) inside the same gate slot.
        Genuine 409 conflicts and other errors pass straight through.
        """
        delays = (0,) + BUSY_RETRY_DELAYS_S
        for attempt, delay in enumerate(delays):
            if delay:
                log.info("clip %s: AI server busy (model unloading); "
                         "retrying in %ss (%d/%d)", clip_id, delay,
                         attempt, len(delays) - 1)
                time.sleep(delay)
            try:
                return _request()
            except BusyError:
                if attempt == len(delays) - 1:
                    raise        # out of retries: fail the clip

    if mode == "mock":
        model_used, result = _mock_result(clip)
    else:
        # The model occasionally returns malformed JSON (fences, prose,
        # a truncated tail). tag_clip retries the call once, inside the
        # same gate slot the caller holds, before failing the clip
        model_used, raw = _request_busy_retry()
        try:
            result = _parse(raw)
        except TaggingError as exc:
            log.warning("clip %s: AI response was not valid JSON (%s); "
                        "retrying once", clip_id, exc)
            model_used, raw = _request_busy_retry()
            result = _parse(raw)      # raises if it is still malformed

    # Open vocabulary: the model starts from the
    # configured list but may add a tag it thinks genuinely fits. New
    # tags are applied to the clip and appended to the stored vocabulary
    # (case-insensitive, no duplicates, under the store's lock).
    vocabulary = [str(v).strip().lower()
                  for v in (settings.get("tag_vocabulary") or [])]
    summary, tags = result
    new_tags = [t for t in tags if vocabulary and t not in vocabulary]
    if new_tags:
        try:
            store.add_vocabulary_tags(new_tags)
        except OSError as exc:
            # the tags still apply; only the vocabulary append failed
            log.warning("clip %s: applied new tag(s) %s but could not "
                        "append them to the vocabulary: %s",
                        clip_id, ", ".join(new_tags), exc)
        log.info("clip %s: model added tag(s) outside the vocabulary: %s",
                 clip_id, ", ".join(new_tags))

    record = _apply_ai_result(clip, summary, tags, model_used, mode,
                              replace=replace)
    if frame_mode == "full_clip" and sampled:
        # how many frames this clip was tagged from, for the progress
        # card's "Frames" row (backfill.py)
        record["frames_sampled"] = sampled
    log.info("tagged clip %s (%s, %s): summary + %d applied tag(s)",
             clip_id, mode, model_used, len(record["tags"]))
    return record


def _parse(raw):
    return parse_ai_response(raw, store.load_settings()["tag_vocabulary"])


async def tag_clip_async(clip, thumbnail_path=None, force_mock=False,
                         frame_mode=None, existing_tags=None,
                         existing_summary=None):
    return await asyncio.to_thread(tag_clip, clip, thumbnail_path,
                                   force_mock, frame_mode, existing_tags,
                                   existing_summary)