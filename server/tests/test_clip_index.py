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
    def __init__(self, cid, camera="House", at="2026-12-30T22:25:05+00:00"):
        self.id, self.name, self.size_bytes = cid, camera, 1000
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


if __name__ == "__main__":
    unittest.main()