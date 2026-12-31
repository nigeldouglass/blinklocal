"""Unit tests for the sync module manifest refresh (clips/index.py).

The manifest lives in blink.sync (a CaseInsensitiveDict in blinkpy
0.26.2). An earlier version read a non-existent .syncs attribute, so
every refresh found zero items and the clip library stayed empty
forever while looking idle.
"""

import asyncio
import datetime
import tempfile
import unittest

from blinkpy.helpers.util import CaseInsensitiveDict

from app.clips import index as idx
from app.clips import services
from app.clips.store import ClipStore


class _Item:
    def __init__(self, name):
        self.name = name
        self.id = name


class _Sync:
    def __init__(self, items):
        self._local_storage = {"manifest": items}


class _DictBlink:
    """blink.sync as a mapping, like blinkpy's CaseInsensitiveDict."""

    def __init__(self, syncs):
        self.sync = syncs

    async def refresh(self):
        pass


class _RealBlink:
    """blink.sync exactly as blinkpy 0.26.2 builds it: a
    CaseInsensitiveDict, which is a MutableMapping and not a dict
    subclass. An isinstance(modules, dict) check misses this shape and
    the manifest then reads as empty (the 297-clips-index-0 bug)."""

    def __init__(self, syncs):
        self.sync = CaseInsensitiveDict(syncs)

    async def refresh(self):
        pass


class _LegacyBlink:
    """Older blinkpy had blink.syncs as a list; the fallback covers it."""

    def __init__(self, syncs):
        self.syncs = syncs

    async def refresh(self):
        pass


class TestRefreshManifest(unittest.TestCase):
    def test_reads_blink_sync_mapping(self):
        blink = _DictBlink({"Outdoor Cameras": _Sync([_Item("a"), _Item("b")])})
        items = asyncio.run(idx._refresh_manifest(blink))[0]
        self.assertEqual([i.name for i in items], ["a", "b"])

    def test_reads_real_case_insensitive_dict(self):
        # The live shape: blinkpy's CaseInsensitiveDict is not a dict
        # subclass, so the mapping check must use collections.abc.Mapping.
        blink = _RealBlink({"Outdoor Cameras": _Sync([_Item("a"), _Item("b")])})
        items = asyncio.run(idx._refresh_manifest(blink))[0]
        self.assertEqual([i.name for i in items], ["a", "b"])

    def test_reads_blink_sync_list_fallback(self):
        blink = _LegacyBlink([_Sync([_Item("a")])])
        items = asyncio.run(idx._refresh_manifest(blink))[0]
        self.assertEqual([i.name for i in items], ["a"])

    def test_no_sync_modules_is_empty_not_an_error(self):
        blink = _DictBlink({})
        items = asyncio.run(idx._refresh_manifest(blink))[0]
        self.assertEqual(items, [])

    def test_sync_modules_helper_handles_both_shapes(self):
        self.assertEqual(len(idx._sync_modules(_DictBlink({"a": _Sync([])}))), 1)
        self.assertEqual(len(idx._sync_modules(_LegacyBlink([_Sync([])]))), 1)
        self.assertEqual(idx._sync_modules(object()), [])


class _Clip:
    def __init__(self, cid, camera="House", at="2026-12-30T22:25:05+00:00", size=None):
        self.id, self.name, self.size_bytes = cid, camera, size or 1000 + cid
        self.created_at = datetime.datetime.fromisoformat(at)


class _Drive:
    """A sync module that, like blinkpy, only ever adds to its list."""

    def __init__(self, clips):
        self.on_drive, self.busy = clips, False
        self.local_storage = True
        self.cameras = {"House ": object()}
        self.motion, self.last_records = {}, {}
        self._local_storage = {"manifest": [], "manifest_stale": True}

    async def update_local_storage_manifest(self):
        st = self._local_storage
        st["manifest_stale"] = self.busy
        if not self.busy:
            known = {c.id for c in st["manifest"]}
            st["manifest"] += [c for c in self.on_drive if c.id not in known]

    async def check_new_videos(self):
        pass


class _Blink:
    def __init__(self, drive):
        self.sync = {"Home": drive}

    async def refresh(self):
        await self.sync["Home"].update_local_storage_manifest()
        return True


class TestClipsGoneFromTheDrive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = ClipStore(tmp.name + "/clips", tmp.name + "/index.json")
        self.drive = _Drive([_Clip(1), _Clip(2)])
        self.blink = _Blink(self.drive)
        idx._registry.clear()
        idx.take_detections()
        self.refresh()

    def refresh(self):
        idx.refresh_index(self.blink, self.store)

    def on_drive(self, cid):
        return self.store.get(cid)["in_manifest"]

    def test_marked_after_two_full_refreshes(self):
        self.drive.on_drive = [_Clip(1)]
        self.refresh()
        self.assertTrue(self.on_drive("2"))
        self.refresh()
        self.assertFalse(self.on_drive("2"))
        self.assertTrue(self.on_drive("1"))
        self.drive.on_drive.append(_Clip(2))
        self.refresh()
        self.assertTrue(self.on_drive("2"))

    def test_nothing_marked_when_the_drive_does_not_answer(self):
        self.drive.busy, self.drive.on_drive = True, [_Clip(1)]
        for _ in range(3):
            self.refresh()
        self.assertTrue(self.on_drive("2"))
        self.assertIsNotNone(idx.get_item("2"))

    def test_nothing_marked_for_an_empty_list_or_unknown_camera(self):
        self.drive.on_drive = []
        for _ in range(3):
            self.refresh()
        self.assertTrue(self.on_drive("1"))
        self.drive.on_drive, self.drive.cameras = [_Clip(1)], {"Porch": 1}
        for _ in range(3):
            self.refresh()
        self.assertTrue(self.on_drive("2"))

    def test_live_recordings_and_extra_fields_are_kept(self):
        self.store.register_recording("live1", "House", "2026-12-30T10:00:00", 5)
        self.store.update("1", share_cached=True, source="x")
        self.refresh()
        self.refresh()
        self.assertEqual(self.store.get("live1")["source"], "live")
        self.assertTrue(self.store.get("1")["share_cached"])
        self.assertEqual(self.store.get("1")["source"], "x")

    def relist(self, *pairs):
        """The same clips, listed under new ids."""
        self.drive.on_drive = [_Clip(new, size=1000 + old) for old, new in pairs]

    def save(self, cid):
        with open(self.store.clip_path(cid), "wb") as f:
            f.write(b"x")
        self.store.update(cid, state="done", cached=True)

    def ids(self):
        return sorted(r["id"] for r in self.store.all_clips())

    def test_a_new_id_is_the_same_clip(self):
        self.save("1")
        self.store.mark(["1"], "favourite", {"by": "Sam"})
        for new in (11, 21, 31):                    # again and again
            self.relist((1, new), (2, 2))
            asyncio.run(idx.check_new_clips(self.blink, self.store))
            self.assertEqual(self.ids(), ["1", "2"])
            self.assertEqual(idx.item_for(self.store.get("1")).id, new)
        self.refresh()
        self.refresh()
        self.assertEqual(self.ids(), ["1", "2"])
        rec = self.store.get("1")
        self.assertEqual((rec["drive_id"], rec["in_manifest"], rec["cached"], rec["state"]),
                         ("31", True, True, "done"))
        self.assertEqual(rec["favourite"], {"by": "Sam"})
        self.relist((1, 1), (2, 2))                 # and back
        self.refresh()
        self.assertNotIn("drive_id", self.store.get("1"))

    def test_a_deleted_clip_stays_deleted(self):
        self.save("1")
        self.relist((2, 2))
        self.refresh()
        self.refresh()
        self.assertIsNone(self.store.remove("1", lambda rec: None))
        self.store = ClipStore(self.store.clips_dir, self.store.index_file)   # a restart
        self.relist((1, 11), (2, 2), (3, 3))
        asyncio.run(idx.check_new_clips(self.blink, self.store))
        self.refresh()
        self.assertEqual(self.ids(), ["2", "3"])

    def test_a_failed_copy_is_tried_again_under_the_new_id(self):
        self.store.update("1", state="failed", error="prepare_download failed")
        self.refresh()
        self.assertEqual(self.store.get("1")["state"], "failed")
        self.relist((1, 11), (2, 2))
        self.refresh()
        rec = self.store.get("1")
        self.assertEqual((rec["state"], rec["error"]), ("indexed", None))

    def test_empty_repeats_go_and_nothing_else_does(self):
        self.save("1")
        clips = self.store._data["clips"]
        old = dict(clips["1"], in_manifest=False, cached=False, state="failed")
        for cid, more in (("7", {}), ("8", {"favourite": {"by": "Sam"}}),
                          ("9", {"state": "queued"}), ("10", {"size": 5, "drive_size": 5})):
            clips[cid] = dict(old, id=cid, **more)
        clips["6"] = dict(old, id="6")
        with open(self.store.clip_path("6"), "wb") as f:
            f.write(b"x")
        self.refresh()
        self.assertEqual(self.ids(), ["1", "10", "2", "6", "8", "9"])

    def test_quick_check_adds_new_clips_and_notes_motion(self):
        self.drive.on_drive.append(_Clip(3))
        self.drive.motion = {"House ": True, "Porch": False}
        self.drive.last_records = {"House ": [
            {"time": "2026-12-30T22:25:05+00:00", "clip": "/local_storage/3"}]}
        self.assertTrue(asyncio.run(idx.check_new_clips(self.blink, self.store)))
        self.assertTrue(self.on_drive("3"))
        self.assertEqual(idx.take_detections(), [{"camera": "House", "clips": [
            {"time": "2026-12-30T22:25:05+00:00", "on_drive": True}]}])
        self.assertEqual(idx.take_detections(), [])
        self.drive.busy = True
        self.assertFalse(asyncio.run(idx.check_new_clips(self.blink, self.store)))

    def test_sync_now_counts_new_clips_and_says_when_the_drive_is_silent(self):
        self.refresh()
        self.drive.on_drive.append(_Clip(3))
        got = asyncio.run(services.sync(self.store, self.blink))
        self.assertEqual(got["new"], 1)
        self.assertEqual(got["last_synced"], services.last_synced())
        self.assertEqual(asyncio.run(services.sync(self.store, self.blink))["new"], 0)
        self.drive.busy = True
        with self.assertRaises(services.ClipServiceError) as caught:
            asyncio.run(services.sync(self.store, self.blink))
        self.assertEqual(caught.exception.message, "The USB drive didn't answer")
        self.assertGreaterEqual(services.last_synced(), got["last_synced"])   # still known


if __name__ == "__main__":
    unittest.main()