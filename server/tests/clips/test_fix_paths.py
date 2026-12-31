"""Regression tests for the CODE-REVIEW clip-path findings.

No Blink login, no network, no ffmpeg: fake items and a temp dir,
as in test_clips.py.
"""
import asyncio
import os
import tempfile
import unittest
from unittest import mock

from app.clips import downloader, index, services, store as store_mod, thumbnails


def make_store(tmp):
    return store_mod.ClipStore(
        os.path.join(tmp, "clips"), os.path.join(tmp, "clips_index.json")
    )


BAD_IDS = ["../secret", "..\\secret", "/etc/passwd", "a/b", "a\\b",
           "..", ".", "", "1/../2", "1\x00", "a b", "%2e%2e/secret"]


class PathValidationTests(unittest.TestCase):
    def test_clip_and_thumb_path_reject_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = make_store(tmp)
            for bad in BAD_IDS:
                with self.assertRaises(ValueError, msg=bad):
                    st.clip_path(bad)
                with self.assertRaises(ValueError, msg=bad):
                    st.thumb_path(bad)
            self.assertTrue(os.path.dirname(st.clip_path("42")).endswith("clips"))
            self.assertEqual(os.path.basename(st.clip_path("42")), "42.mp4")

    def test_validate_and_is_valid(self):
        self.assertEqual(store_mod.validate_clip_id(42), "42")
        self.assertTrue(store_mod.is_valid_clip_id("abc-1_2"))
        for bad in BAD_IDS:
            self.assertFalse(store_mod.is_valid_clip_id(bad), bad)

    def test_services_reject_traversal_before_filesystem(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = make_store(tmp)
            st.merge_manifest([{"id": 1, "camera": "Driveway",
                                "timestamp": "2026-12-27T10:00:00", "size": 100}])
            for bad in BAD_IDS:
                for fn in (services.clip_detail, services.thumbnail_file,
                           services.video_file, services.enqueue_download):
                    with self.assertRaises(services.ClipServiceError) as ctx:
                        fn(st, bad)
                    self.assertEqual(ctx.exception.status, 404, (fn, bad))
            # Index lookup also blocks well-formed but unknown IDs.
            with self.assertRaises(services.ClipServiceError):
                services.video_file(st, "999")

    def test_merge_manifest_skips_unsafe_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = make_store(tmp)
            st.merge_manifest([
                {"id": "../evil", "camera": "X", "timestamp": "2026-12-27T10:00:00", "size": 1},
                {"id": 7, "camera": "Y", "timestamp": "2026-12-27T10:00:00", "size": 1},
            ])
            self.assertIsNone(st.get("../evil"))
            self.assertIsNotNone(st.get("7"))

    def test_make_thumbnail_rejects_bad_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                thumbnails.make_thumbnail(
                    os.path.join(tmp, "..", "x.mp4"), os.path.join(tmp, "x.jpg"))
            with self.assertRaises(ValueError):
                thumbnails.make_thumbnail(
                    os.path.join(tmp, "1.mp4"), os.path.join(tmp, "2.jpg"))

    def test_downloader_rejects_bad_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(downloader.loop, "run_sync") as rs:
                with self.assertRaises(downloader.DownloadError):
                    downloader.download_clip(object(), object(),
                                             os.path.join(tmp, "..", "evil.mp4"))
                rs.assert_not_called()


if __name__ == "__main__":
    unittest.main()
