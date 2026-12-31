"""Service functions behind the /api/clips endpoints.

Kept apart from router.py so they can be tested (and reused) without
FastAPI. Each returns plain data or raises ClipServiceError with an
HTTP status the router maps.
"""

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone

from ..usbdrive import store as usb_drive
from . import index, store as store_mod

log = logging.getLogger("blink_app.clips")


class ClipServiceError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def list_clips(store, camera=None, day=None, q=None, cached=None, tags=None,
               limit=200, offset=0):
    """Library listing. cached=True keeps only clips downloaded to the
    NAS; tags is a list (or comma-separated string) of tags, a clip
    matches if it carries any of them. All filters combine with q."""
    if isinstance(tags, str):
        tags = [t for t in tags.split(",") if t.strip()]
    tag_ids = _ids_with_tags(tags, store) if tags else None
    tag_map = _ai_tag_map()
    origin_map = _ai_tag_origins()
    summaries = _ai_summaries()
    clips = store.search(camera=camera, day=day, q=q, cached=cached,
                         ids=tag_ids)
    total = len(clips)
    page = clips[offset:offset + limit] if limit else clips[offset:]
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "summary": store.summary(),
        "cameras": store.cameras(),
        "clips": [_with_tags(c, tag_map, origin_map, summaries)
                  for c in page],
    }


def _require_clip(store, clip_id):
    """Return the indexed record, or raise 404. Only entry point for a
    client-supplied clip ID: it must be a safe path component and
    already be in the index before any filesystem use."""
    if not store_mod.is_valid_clip_id(clip_id):
        raise ClipServiceError(404, f"clip {clip_id} not found")
    rec = store.get(clip_id)
    if rec is None:
        raise ClipServiceError(404, f"clip {clip_id} not found")
    return rec


def clip_detail(store, clip_id):
    return _with_tags(_require_clip(store, clip_id))


def queue_state(store):
    return store.queue_state()


def enqueue_download(store, clip_id):
    rec = _require_clip(store, clip_id)
    if rec.get("state") == store_mod.STATE_DONE and rec.get("cached"):
        return _with_urls(rec), 200  # already here
    if rec.get("in_manifest") is False:
        raise ClipServiceError(410, "This clip is no longer on the USB drive.")
    waits = usb_drive.waits(rec)
    if waits:
        raise ClipServiceError(409, waits)
    out = store.enqueue(clip_id)
    return _with_urls(out), 202


def refresh(store, blink):
    if blink is None:
        raise ClipServiceError(409, "not logged in to Blink")
    try:
        n = index.refresh_index(blink, store)
    except Exception as exc:
        raise ClipServiceError(
            502, f"could not read the sync module manifest: {exc}"
        ) from exc
    return {"indexed": n, "updated_at": store.updated_at,
            "summary": store.summary()}


def _iso(unix):
    return datetime.fromtimestamp(unix, timezone.utc).isoformat(
        timespec="seconds") if unix else None


def last_synced():
    """When the USB drive last gave its list of clips, or None."""
    return _iso(index.last_answer["drive"])


async def sync(store, blink):
    """Look for new clips now, because somebody asked. A full refresh would
    not do: blinkpy skips one that follows another within 30 seconds."""
    if blink is None:
        raise ClipServiceError(409, "This server is not signed in to Blink.")
    began = time.time()
    before = {str(rec["id"]) for rec in store.all_clips()}
    try:
        await index.check_new_clips(blink, store)
    except Exception as exc:  # noqa: BLE001 - Blink or the drive, said below
        log.warning("sync: could not check for new clips: %s", exc)
    # Only a list from the drive counts, not that the question was asked.
    if (index.last_answer["drive"] or 0) < began:
        raise ClipServiceError(502, "The USB drive didn't answer")
    new = sum(str(rec["id"]) not in before for rec in store.all_clips())
    return {"new": new, "last_synced": last_synced()}


def cached_clip_ids(store):
    return sorted(str(rec["id"]) for rec in store.all_clips()
                  if rec.get("cached"))


def regenerate_thumbnails(store, maker=None):
    """Re-grab thumbnails for the clips already cached on the NAS.

    Uncached clips are left alone: a thumbnail is a frame of the clip
    video, so they need the file on disk first (queue the download).
    maker(video_path, thumb_path) is injectable for tests; the default
    is thumbnails.make_thumbnail (ffmpeg, 3 s in / midpoint). Returns
    (done, failed).
    """
    from . import thumbnails as thumb_mod

    maker = maker or thumb_mod.make_thumbnail
    done = failed = 0
    for cid in cached_clip_ids(store):
        try:
            video = store.clip_path(cid)
            maker(video, store.thumb_path(cid))
            store.update(cid, thumbnail_cached=True)
            store.clear_strays(cid)
            done += 1
        except Exception:
            log.exception("thumbnail regeneration failed for %s", cid)
            failed += 1
    return done, failed


_REGEN_LOCK = threading.Lock()
_REGEN_RUNNING = False


class RegenerationRunning(RuntimeError):
    pass


def start_regeneration(store):
    """Run regenerate_thumbnails on a daemon thread; one at a time.

    Returns {"queued": n_cached, "uncached": n_uncached}. Raises
    RegenerationRunning when one is already in flight, so pressing
    the button repeatedly cannot stack threads.
    """
    global _REGEN_RUNNING
    cached = cached_clip_ids(store)
    uncached = len(store.all_clips()) - len(cached)
    with _REGEN_LOCK:
        if _REGEN_RUNNING:
            raise RegenerationRunning()
        _REGEN_RUNNING = True

    def _run():
        global _REGEN_RUNNING
        try:
            regenerate_thumbnails(store)
        finally:
            with _REGEN_LOCK:
                _REGEN_RUNNING = False

    threading.Thread(target=_run, daemon=True).start()
    return {"queued": len(cached), "uncached": uncached}


def _with_urls(rec):
    out = dict(rec)
    out["day"] = store_mod.day_bucket(rec.get("timestamp"))
    out["video_url"] = f"/api/clips/{rec['id']}/video"
    out["thumbnail_url"] = (
        f"/api/clips/{rec['id']}/thumbnail" if rec.get("thumbnail_cached")
        else None
    )
    return out


# ---------- tags (read from the AI tagging metadata) -------------------
# The ai feature writes data/ai/metadata/<clip_id>.json with the tags
# applied to each clip. The clips feature reads that folder read-only
# to offer and filter by tags; it never writes there. AI_METADATA_DIR
# can point elsewhere (settings.py / env).

def _ai_tag_map():
    """clip_id -> list of applied tags, from the AI metadata folder.

    One call lists the folder once; callers that render many clips pass
    the result on rather than calling it per row."""
    from . import settings

    out = {}
    try:
        names = os.listdir(settings.AI_METADATA_DIR)
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json") or name == "metadata.json":
            continue
        cid = name[:-len(".json")]
        try:
            with open(os.path.join(settings.AI_METADATA_DIR, name),
                      encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            continue
        tags = rec.get("tags") if isinstance(rec, dict) else None
        if isinstance(tags, list):
            tags = [str(t).strip() for t in tags if str(t).strip()]
            if tags:
                out[cid] = tags
    return out


def _ai_tag_origins():
    """clip_id -> {lowercased tag: "ai"/"user"}, one listing of the AI
    metadata folder. Records written before origins existed get "ai" for
    their tags: they all came from the tagger (open-vocabulary change,
    29 December). The UI draws "ai" tags dashed and "user" tags solid."""
    from . import settings

    out = {}
    try:
        names = os.listdir(settings.AI_METADATA_DIR)
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json") or name == "metadata.json":
            continue
        cid = name[:-len(".json")]
        try:
            with open(os.path.join(settings.AI_METADATA_DIR, name),
                      encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        tags = rec.get("tags")
        origins = rec.get("tag_origins")
        origins = ({str(k).strip().lower(): str(v)
                    for k, v in origins.items()} if isinstance(origins, dict)
                   else {})
        if isinstance(tags, list):
            for t in tags:
                t = str(t).strip()
                if t:
                    origins.setdefault(t.lower(), "ai")
        out[cid] = origins
    return out


def _ai_summaries():
    """clip_id -> one-sentence summary, from the AI metadata folder.

    The tagger writes "summary" next to the tags (a
    brief sentence of what happened in the clip, shown in the Library to
    say why the clip was active). Clips tagged before summaries existed,
    or a model that returned none, get no entry: the row shows nothing,
    never a placeholder."""
    from . import settings

    out = {}
    try:
        names = os.listdir(settings.AI_METADATA_DIR)
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json") or name == "metadata.json":
            continue
        cid = name[:-len(".json")]
        try:
            with open(os.path.join(settings.AI_METADATA_DIR, name),
                      encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        summary = str(rec.get("summary") or "").strip()
        if summary:
            out[str(cid)] = summary
    return out


def _clip_tags(rec, tag_map=None):
    """The tags on one clip record: applied AI tags plus any tags
    already stored on the index record."""
    if tag_map is None:
        tag_map = _ai_tag_map()
    tags = list(tag_map.get(str(rec.get("id")), []))
    extra = rec.get("tags")
    if isinstance(extra, list):
        tags.extend(str(t).strip() for t in extra if str(t).strip())
    seen, out = set(), []
    for t in tags:
        if t.casefold() not in seen:
            seen.add(t.casefold())
            out.append(t)
    return out


def all_tags(store):
    """Every distinct tag present across the clips, sorted: applied AI
    tags plus tags stored on index records. Deduped case-insensitively
    ("person" and "Person" are one tag for filtering), preferring the
    all-lowercase spelling when both exist."""
    raw = set()
    for tags_list in _ai_tag_map().values():
        raw.update(tags_list)
    for rec in store.all_clips():
        extra = rec.get("tags")
        if isinstance(extra, list):
            raw.update(str(t).strip() for t in extra if str(t).strip())
    groups = {}
    for t in raw:
        groups.setdefault(t.casefold(), set()).add(t)
    out = []
    for key in sorted(groups):
        spellings = groups[key]
        lower = sorted(s for s in spellings if s == s.lower())
        out.append(lower[0] if lower else sorted(spellings)[0])
    return out


def all_tag_origins(store):
    """{lowercased tag: "ai"/"user"} across the library, for the tag
    filter panel to draw AI-origin tags dashed.

    A tag counts as AI's when any clip carries it with AI origin; tags
    that only ever came from the index records count as the user's."""
    origins = {}
    for rec in store.all_clips():
        extra = rec.get("tags")
        if isinstance(extra, list):
            for t in extra:
                t = str(t).strip().lower()
                if t:
                    origins.setdefault(t, "user")
    for cid, row_origins in _ai_tag_origins().items():
        for low, o in row_origins.items():
            if o == "ai" or low not in origins:
                origins[low] = o
    return origins


def all_tag_counts(store):
    """{lowercased tag: number of clips carrying it}, for the tag filter
    panel's count column. A clip counts once per tag even when the tag
    appears on both the AI metadata and the index record."""
    tag_map = _ai_tag_map()
    counts = {}
    for rec in store.all_clips():
        seen = set()
        for t in _clip_tags(rec, tag_map):
            seen.add(str(t).strip().casefold())
        for low in seen:
            counts[low] = counts.get(low, 0) + 1
    return counts


def _ids_with_tags(tags, store=None):
    """Clip ids carrying any of the given tags (case-insensitive), from
    the AI metadata folder and, when a store is given, from tags stored
    on the index records too. all_tags() offers both sources, so the
    filter has to look at both or a tag from the index would be listed
    but match nothing."""
    wanted = {str(t).strip().casefold() for t in tags if str(t).strip()}
    ids = set()
    for cid, tags_list in _ai_tag_map().items():
        if any(t.casefold() in wanted for t in tags_list):
            ids.add(str(cid))
    if store is not None:
        for rec in store.all_clips():
            extra = rec.get("tags")
            if not isinstance(extra, list):
                continue
            if any(str(t).strip().casefold() in wanted for t in extra):
                ids.add(str(rec.get("id")))
    return ids


def _with_tags(rec, tag_map=None, origin_map=None, summaries=None):
    out = _with_urls(rec)
    out["tags"] = _clip_tags(rec, tag_map)
    # per-tag origin for the row chips: "ai" draws dashed, "user" solid
    if origin_map is None:
        origin_map = _ai_tag_origins()
    out["tag_origins"] = origin_map.get(str(rec.get("id")), {})
    # one-sentence summary of what happened, for the Library row (empty
    # string when the tagger returned none: the row shows nothing)
    if summaries is None:
        summaries = _ai_summaries()
    out["ai_summary"] = summaries.get(str(rec.get("id")), "")
    return out


def thumbnail_file(store, clip_id):
    rec = _require_clip(store, clip_id)
    path = store.thumb_path(clip_id)
    if not rec.get("thumbnail_cached") or not os.path.exists(path):
        raise ClipServiceError(404, "no thumbnail cached for this clip")
    return path


def video_file(store, clip_id):
    rec = _require_clip(store, clip_id)
    path = store.clip_path(clip_id)
    if not rec.get("cached") or not os.path.exists(path):
        raise ClipServiceError(
            404, "clip not downloaded yet; POST /api/clips/"
            f"{clip_id}/download first"
        )
    return path