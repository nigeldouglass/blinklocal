"""Local cache usage and cleanup for the recording module.

The cache is the local copy of clips in CLIPS_DIR (owned by the clips
module); this module reads that store (imported from ..clips, never
modified here) and removes local files when the caps are exceeded.

Cleanup rules, per the agreed design:
  - only local files are ever deleted. Nothing on the Blink USB drive
    is touched; blinkpy has no delete API and the app's no-delete rule
    covers the drive, not this folder;
  - a clip that is not on the USB drive (deleted there, or recorded in
    this app) is kept, because the local file is the only copy. Only
    its copy for sharing goes, which can be made again;
  - a favourite is kept in the same way;
  - oldest-first by clip timestamp, so recent clips stay cached;
  - a clip cleanup removes is put back to clip state "indexed" (so it
    can be re-downloaded by hand from the clip library) and its id is
    added to the eviction list, so the scheduler does not re-download
    it automatically and fight the cap;
  - dry runs compute what would go without touching the disk.

A "GB" here is 1024^3 bytes (a gibibyte), like most disk tools.
"""

import os

from ..clips import store as clips_store

GB = 1024 ** 3


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass  # already gone; nothing to free


def usage(store):
    """What the local cache holds now, measured from disk."""
    clip_bytes = 0
    thumb_bytes = 0
    share_bytes = 0
    cached_count = 0
    thumb_count = 0
    for rec in store.all_clips():
        share_bytes += _size(store.share_path(rec["id"]))
        if rec.get("cached"):
            clip_bytes += _size(store.clip_path(rec["id"]))
            cached_count += 1
        if rec.get("thumbnail_cached"):
            thumb_bytes += _size(store.thumb_path(rec["id"]))
            thumb_count += 1
    return {
        "clip_bytes": clip_bytes,
        "thumb_bytes": thumb_bytes,
        "share_bytes": share_bytes,
        "bytes": clip_bytes + thumb_bytes + share_bytes,
        "cached_clips": cached_count,
        "cached_thumbnails": thumb_count,
    }


def over_cap(usage_info, cache_cfg):
    """True when the cache is past either cap."""
    max_gb = cache_cfg.get("max_gb")
    max_clips = cache_cfg.get("max_clips") or 0
    size_over = max_gb is not None and usage_info["bytes"] > max_gb * GB
    count_over = max_clips > 0 and usage_info["cached_clips"] > max_clips
    return size_over or count_over


def cap_reason(usage_info, cache_cfg):
    max_gb = cache_cfg.get("max_gb")
    max_clips = cache_cfg.get("max_clips") or 0
    reasons = []
    if max_gb is not None and usage_info["bytes"] > max_gb * GB:
        reasons.append("size")
    if max_clips > 0 and usage_info["cached_clips"] > max_clips:
        reasons.append("count")
    return reasons


def cleanup(store, state, cache_cfg, dry_run=False):
    """Bring the cache back under its caps by removing oldest cached
    clips first. Returns a result dict; see the module docstring for
    what is and is not touched."""
    now_usage = usage(store)
    reasons = cap_reason(now_usage, cache_cfg)
    result = {
        "ran": True,
        "dry_run": dry_run,
        "removed": 0,
        "freed_bytes": 0,
        "evicted": [],
        "over_cap": bool(reasons),
        "reasons": reasons,
        "usage_before": now_usage,
    }
    if not reasons:
        return result

    # Cached clips only, oldest first.
    candidates = [
        rec for rec in store.all_clips()
        if rec.get("state") == clips_store.STATE_DONE
        and (rec.get("cached") or rec.get("thumbnail_cached"))
    ]
    candidates.sort(key=lambda r: (r.get("timestamp") or "", r.get("id") or ""))

    running = dict(now_usage)
    for rec in candidates:
        if not over_cap(running, cache_cfg):
            break
        clip_id = rec["id"]
        # Snapshot the flags first: all_clips() returns live records,
        # so store.update() below would clear them mid-loop.
        was_cached = rec.get("cached")
        had_thumb = rec.get("thumbnail_cached")
        clip_freed = _size(store.clip_path(clip_id)) if was_cached else 0
        thumb_freed = _size(store.thumb_path(clip_id)) if had_thumb else 0
        share_freed = _size(store.share_path(clip_id))
        if rec.get("in_manifest") is False or rec.get("favourite"):
            if share_freed:
                if not dry_run:
                    _remove(store.share_path(clip_id))
                    store.update(clip_id, share_cached=False)
                running["bytes"] -= share_freed
                running["share_bytes"] -= share_freed
                result["freed_bytes"] += share_freed
            continue
        freed = clip_freed + thumb_freed + share_freed
        if not dry_run:
            for path in (store.clip_path(clip_id), store.thumb_path(clip_id),
                         store.share_path(clip_id)):
                _remove(path)
            # Back to "indexed" so it can be re-downloaded by hand;
            # the eviction list keeps the scheduler from doing it.
            store.update(clip_id, cached=False, thumbnail_cached=False,
                         share_cached=False,
                         state=clips_store.STATE_INDEXED, error=None)
            state.mark_evicted([clip_id])
        running["bytes"] -= freed
        running["clip_bytes"] -= clip_freed
        running["thumb_bytes"] -= thumb_freed
        running["share_bytes"] -= share_freed
        if was_cached:
            running["cached_clips"] -= 1
        result["removed"] += 1
        result["freed_bytes"] += freed
        result["evicted"].append(clip_id)

    result["usage_after"] = {
        "bytes": max(0, running["bytes"]),
        "cached_clips": max(0, running["cached_clips"]),
    }
    return result
