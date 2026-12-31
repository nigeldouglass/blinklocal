"""Tagging new clips as they arrive (auto-tag on download).

When the download worker finishes a clip (mp4 and thumbnail on disk),
the clips module calls schedule() here from the worker thread. The
tagging itself runs on its own daemon thread so the worker never waits
on the model, and it goes through the same gate.gated() limit as the
backfill, so new-clip tagging and a running backfill share the
"Tags at once" budget.

Keeps trying while the model is unavailable. tag_clip() already retries omlx's
transient 409s itself; this adds longer waits for the other retryable
failures (timeout, connection refused, the model staying busy after
its built-in retries) and gives up on a response the model keeps
returning malformed, leaving the clip for the backfill button.

Toggle: data/ai/settings.json, "auto_tag_new_clips" (default true),
set from the AI tagging settings screen. With no AI server configured
the effective mode is the mock dry-run, which only writes fake
metadata, so nothing is tagged automatically in that case; the
backfill button still tags on demand.
"""

import logging
import os
import threading
import time

from . import gate, gave_up, service, store

log = logging.getLogger("blinklocal.ai.autotag")

# Waits between attempts when the AI server cannot be reached or stays
# busy: about 12 minutes of trying in total before giving up. The clip
# is left untagged, and the backfill (or the next restart's redo) can
# still pick it up.
RETRY_DELAYS_S = (15, 30, 60, 120, 300, 300)

# A response the model keeps returning malformed gets fewer tries: it
# is a prompt/model problem, not a busy server.
MAX_PERMANENT_TRIES = 3

_lock = threading.Lock()
_inflight = set()


def _ai_mock_env():
    return os.environ.get("AI_MOCK", "").strip().lower() in ("1", "true", "yes")


def schedule(clip_store, record, on_tagged=None):
    """Queue AI tagging for a clip that just finished downloading.

    Called from the worker thread; returns immediately and never
    raises. Skips quietly when the toggle is off, the clip already
    carries tags, no AI server is configured, or a tagging attempt for
    the clip is already running. on_tagged(record, tagging_record) is
    called once the tags are saved.
    """
    try:
        settings = store.load_settings()
        if not settings.get("auto_tag_new_clips", True):
            return
        if service.effective_mode(settings) == "mock" and not _ai_mock_env():
            # Nothing configured: the mock dry-run would write made-up
            # tags. Leave the clip untagged for the backfill button.
            return
        clip_id = str(record.get("id") or "")
        if not clip_id:
            return
        try:
            tagged = service.is_tagged(clip_id)
        except Exception:
            tagged = False
        if tagged:
            return  # already tagged (Tag with AI, or a redo already ran)
        with _lock:
            if clip_id in _inflight:
                return
            _inflight.add(clip_id)
        threading.Thread(target=_run, args=(clip_store, record, on_tagged),
                         daemon=True, name=f"autotag-{clip_id}").start()
    except Exception:
        log.exception("auto-tag kick-off failed for clip %s",
                      (record or {}).get("id"))


def _run(clip_store, record, on_tagged=None):
    clip_id = str(record.get("id"))
    try:
        clip_path = clip_store.clip_path(clip_id)
    except Exception:
        clip_path = record.get("path")
    clip = {
        "id": clip_id,
        "camera": record.get("camera"),
        "timestamp": record.get("timestamp"),
        "duration_s": record.get("duration"),
        "size_bytes": record.get("size"),
        "clip_path": clip_path,
    }
    try:
        tries = 0            # retryable failures (busy, timeout, offline)
        permanent = 0        # malformed responses from the model
        while True:
            if tries + permanent and clip_store.get(clip_id) is None:
                return           # deleted while waiting to try again
            try:
                with gate.gated():
                    rec = service.tag_clip(clip)
                log.info("auto-tagged new clip %s: %s", clip_id,
                         ", ".join(rec.get("tags") or []) or "no tags")
                if on_tagged is not None:
                    try:
                        on_tagged(record, rec)
                    except Exception:
                        log.exception("after-tagging step failed for %s",
                                      clip_id)
                return
            except service.TaggingError as exc:
                if isinstance(exc, service.RetryableTaggingError):
                    tries += 1
                    if tries > len(RETRY_DELAYS_S):
                        log.warning("auto-tag for clip %s gave up after %d "
                                    "tries (%s); run a backfill to retry",
                                    clip_id, tries, exc)
                        gave_up.note(clip_id, exc)
                        return
                    delay = RETRY_DELAYS_S[min(tries - 1, len(RETRY_DELAYS_S) - 1)]
                    log.info("auto-tag for clip %s retrying in %ss: %s",
                             clip_id, delay, exc)
                else:
                    permanent += 1
                    if permanent >= MAX_PERMANENT_TRIES:
                        log.warning("auto-tag for clip %s gave up after %d "
                                    "tries (%s); run a backfill to retry",
                                    clip_id, permanent, exc)
                        gave_up.note(clip_id, exc)
                        return
                    delay = RETRY_DELAYS_S[min(tries, len(RETRY_DELAYS_S) - 1)]
                    log.info("auto-tag for clip %s retrying in %ss: %s",
                             clip_id, delay, exc)
                time.sleep(delay)
    except Exception:
        log.exception("auto-tag for clip %s failed", clip_id)
    finally:
        with _lock:
            _inflight.discard(clip_id)