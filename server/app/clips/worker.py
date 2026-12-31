"""The download queue worker.

A small pool of daemon threads (settings.download_concurrency(), 1-4,
default 3) that polls the ClipStore for queued clips and, one clip per
thread: downloads the mp4 from the sync module, ffprobes it, and
extracts the thumbnail (3 s in, midpoint for short clips). States go
indexed -> queued -> downloading -> done | failed and are persisted by
the store, so a restart shows what was in flight.

Each clip is taken with store.claim_next(), which marks it downloading
and returns it in the same locked step, so two threads never start the
same clip. Interrupting a run is safe: the downloader writes a .part
file and moves it into place only when the clip is complete, so a
restart leaves no half clip on disk and the clip stays queued or is
marked failed, never done.

process_next() does one clip end to end and is what the tests drive
directly; the pool calls the same method.
"""

import datetime
import logging
import threading
import time
import traceback

from ..usbdrive import store as usb_drive
from .. import camera_use
from . import (downloader, index, settings, settings_store,
               store as store_mod, thumbnails, transcode)

log = logging.getLogger("blink_…orker")


class ClipWorker:
    """Drains the download queue with up to `concurrency` threads.

    concurrency defaults to settings.download_concurrency() (env
    CLIPS_DOWNLOAD_CONCURRENCY, 1-4, default 3) and can be passed in
    for tests or an unusual setup.
    """

    def __init__(self, store, get_blink, poll_seconds=2.0,
                 make_thumbnails=True, concurrency=None, on_downloaded=None,
                 make_share=True):
        self.store = store
        self.get_blink = get_blink
        self.poll_seconds = poll_seconds
        self.make_thumbnails = make_thumbnails
        # Messages-safe <id>_share.mp4 after every download so pressing
        # Share is instant (iMessage would not send
        # the Blink MP4 as-is). A failed variant never fails the clip;
        # the Settings backfill or the /file on-demand fallback makes
        # it later. The flag is for tests that skip ffmpeg.
        self.make_share = make_share
        self.concurrency = _concurrency(concurrency)
        # Called with the finished record once a clip is fully cached
        # (state done). Runs on the worker thread, so it must not block:
        # the clips module wires it to the AI auto-tag kick-off
        # (ai/autotag.py), which spawns its own thread.
        self.on_downloaded = on_downloaded
        self._stop = threading.Event()
        self._threads = []
        self._in_flight = 0
        self._in_flight_lock = threading.Lock()

    # ---------- lifecycle ----------

    def start(self):
        """Start the pool. Idempotent-ish: calling it twice would start
        a second pool, so it clears any previous one first."""
        self.stop(timeout=0)
        self._stop.clear()
        self._threads = []
        for n in range(self.concurrency):
            t = threading.Thread(target=self._loop,
                                 name=f"clip-worker-{n + 1}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("download worker started: %s clip%s at a time",
                 self.concurrency, "" if self.concurrency == 1 else "s")
        return self

    def stop(self, timeout=2.0):
        """Signal every thread to stop and give them up to `timeout`
        seconds in total to notice. In-flight downloads are abandoned
        mid-write (the .part file is left behind, not the clip) and the
        clip stays queued or is marked failed, so a stop is safe."""
        self._stop.set()
        deadline = time.monotonic() + max(0.0, timeout)
        running = 0
        for t in self._threads:
            t.join(max(0.0, deadline - time.monotonic()))
            if t.is_alive():
                running += 1
        if running:
            log.info("download worker stopped; %s download(s) still "
                     "finishing in the background", running)
        self._threads = []

    def is_alive(self):
        return any(t.is_alive() for t in self._threads)

    @property
    def in_flight(self):
        with self._in_flight_lock:
            return self._in_flight

    # ---------- the pool ----------

    def _loop(self):
        while not self._stop.wait(self.poll_seconds):
            if camera_use.in_use():
                continue      # a camera is sending a picture; copy after it
            try:
                self.process_next()
            except Exception:
                log.error("worker loop error:\n%s", traceback.format_exc())

    def process_next(self):
        """One queued clip, end to end. Returns the finished record or
        None if the queue is empty."""
        # Clips whose drive is ejected or missing wait for it.
        rec = self.store.claim_next(skip=usb_drive.waits)
        if rec is None:
            return None
        clip_id = rec["id"]
        with self._in_flight_lock:
            self._in_flight += 1
        try:
            self._download_and_thumbnail(rec)
        except downloader.DownloadError as exc:
            log.warning("clip %s failed: %s", clip_id, exc)
            now = self.store.get(clip_id) or rec
            if now.get("drive_id") != rec.get("drive_id"):
                # Blink gave it a new id meanwhile, so that one is next.
                self.store.update(clip_id, state=store_mod.STATE_QUEUED)
            else:
                self.store.update(clip_id, state=store_mod.STATE_FAILED,
                                  error=str(exc))
        except Exception as exc:
            log.error("clip %s failed unexpectedly:\n%s", clip_id,
                      traceback.format_exc())
            self.store.update(clip_id, state=store_mod.STATE_FAILED,
                              error=f"{type(exc).__name__}: {exc}")
        finally:
            with self._in_flight_lock:
                self._in_flight -= 1
        return self.store.get(clip_id)

    def _download_and_thumbnail(self, rec):
        clip_id = rec["id"]
        blink = self.get_blink()
        if blink is None:
            # Put it back in the queue: the user has not logged in yet.
            self.store.update(clip_id, state=store_mod.STATE_QUEUED,
                              error="waiting for Blink login")
            return

        item = index.item_for(self.store.get(clip_id) or rec)
        if item is None:
            # Index file survived a restart but the manifest registry
            # did not: try one refresh before giving up.
            try:
                index.refresh_index(blink, self.store)
            except Exception as exc:
                log.debug("manifest refresh for clip %s failed: %s",
                          clip_id, exc)
            item = index.item_for(self.store.get(clip_id) or rec)
        if item is None:
            raise downloader.DownloadError(
                "clip is not on the drive's manifest any more"
            )

        dest = self.store.clip_path(clip_id)
        downloader.download_clip(blink, item, dest)
        self.store.update(clip_id, cached=True)

        if self.make_thumbnails and settings_store.auto_thumbnail():
            # The app's "Auto-generate" switch (data/settings.json) is
            # the live setting; the constructor flag is for tests and
            # callers that want thumbnails off altogether.
            thumb = self.store.thumb_path(clip_id)
            try:
                info = thumbnails.make_thumbnail(dest, thumb)
                self.store.update(
                    clip_id,
                    duration=info["duration"],
                    width=info["width"],
                    height=info["height"],
                    thumbnail_cached=True,
                    thumbnail_offset=info["offset"],
                    error=None,
                )
            except thumbnails.ThumbnailError as exc:
                # The clip is still usable without a thumbnail.
                log.warning("clip %s downloaded but thumbnail failed: %s",
                            clip_id, exc)
                self.store.update(clip_id, thumbnail_cached=False,
                                  error=None)

        if self.make_share:
            # The Messages-safe variant, beside the original. Never
            # fails the download: the backfill or the /file on-demand
            # fallback can make it later.
            try:
                transcode.make_share_variant(
                    dest, self.store.share_path(clip_id))
                self.store.update(clip_id, share_cached=True,
                                  error=None)
            except (transcode.ShareError, ValueError) as exc:
                log.warning("clip %s downloaded but share variant "
                            "failed: %s", clip_id, exc)
                self.store.update(clip_id, share_cached=False)

        self.store.update(
            clip_id,
            state=store_mod.STATE_DONE,
            finished_at=datetime.datetime.now().isoformat(timespec="seconds"),
        )

        # What happens next (AI auto-tag on arrival).
        # Never let it affect the download outcome, and it must return
        # quickly since this thread carries on to the next queued clip.
        if self.on_downloaded is not None:
            try:
                self.on_downloaded(self.store.get(clip_id) or rec)
            except Exception:
                log.exception("post-download hook failed for clip %s",
                              clip_id)


def _concurrency(value):
    """Clamp a passed-in concurrency, else use the setting."""
    if value is None:
        return settings.download_concurrency()
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = settings.download_concurrency()
    return max(1, min(n, settings.DOWNLOAD_CONCURRENCY_MAX))