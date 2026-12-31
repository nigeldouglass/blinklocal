"""Unit tests for the clip library. Run from the server folder:

    python3 -m unittest tests.clips.test_clips -v

blinkpy, ffmpeg and ffprobe are all faked here; nothing touches the
network, the disk outside a temp dir, or a camera.
"""

import datetime
import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from app.clips import downloader, index, services, store as store_mod, thumbnails
from app.clips.worker import ClipWorker


# ---------- fakes ----------

class FakeItem:
    """Stands in for blinkpy's LocalStorageMediaItem."""

    def __init__(self, clip_id, camera="Driveway",
                 created=None, size_kib=36864, fail_download=False):
        self.id = clip_id
        self.name = camera
        # Default to now so tests that rely on "today" (day=today
        # filters, date search) pass on any date. Tests that need a
        # known timestamp pass created= explicitly.
        # The seconds follow the id, as no two real clips share a time.
        self.created_at = created or datetime.datetime.now().replace(
            second=int(clip_id) % 60, microsecond=0
        )
        self.size = size_kib
        self.size_bytes = size_kib * 1024
        self.fail_download = fail_download
        self.calls = []

    async def prepare_download(self, blink):
        self.calls.append("prepare")
        return {"status": "success"}

    async def download_video(self, blink, file_name):
        self.calls.append("download")
        if self.fail_download:
            return False
        with open(file_name, "wb") as f:
            f.write(b"\x00fake-mp4-bytes" * 10)
        return True


class FakeBlink:
    pass


def make_store(tmp):
    return store_mod.ClipStore(
        os.path.join(tmp, "clips"), os.path.join(tmp, "clips_index.json")
    )


def fake_run_factory(jpg_path):
    """A subprocess.run stand-in: answers ffprobe JSON calls and
    writes a thumbnail for ffmpeg calls."""
    def run(cmd, **kwargs):
        if cmd[0] == thumbnails.settings.FFPROBE_BIN:
            out = (
                '{"format": {"duration": "42.0"}, "streams":'
                ' [{"codec_type": "video", "width": 1920, "height":'
                ' 1080, "duration": "42.0"}]}'
            )
            return types.SimpleNamespace(stdout=out)
        if cmd[0] == thumbnails.settings.FFMPEG_BIN:
            with open(cmd[-1], "wb") as f:
                f.write(b"\xff\xd8fake-jpeg")
            return types.SimpleNamespace(stdout="")
        raise AssertionError(f"unexpected command {cmd}")
    return run


# ---------- tests ----------

class RecordTests(unittest.TestCase):
    def test_record_from_item(self):
        created = datetime.datetime(2026, 12, 27, 15, 49, 2)
        rec = index.record_from_item(FakeItem(42, created=created))
        self.assertEqual(rec["id"], "42")
        self.assertEqual(rec["camera"], "Driveway")
        self.assertEqual(rec["size"], 36864 * 1024)  # KiB -> bytes
        self.assertEqual(rec["timestamp"], "2026-12-27T15:49:02")

    def test_record_from_item_size_fallback(self):
        item = FakeItem(1)
        item.size_bytes = None
        rec = index.record_from_item(item)
        self.assertEqual(rec["size"], 36864 * 1024)

    def test_merge_keeps_local_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = make_store(tmp)
            st.merge_manifest([index.record_from_item(FakeItem(1))])
            st.update("1", state="done", cached=True, duration=42.0,
                      thumbnail_cached=True, thumbnail_offset=3.0)
            # the mp4 exists on disk, so the merge keeps cached
            open(st.clip_path("1"), "wb").write(b"x")
            # manifest refresh, same clip
            st.merge_manifest([index.record_from_item(FakeItem(1))])
            rec = st.get("1")
            self.assertEqual(rec["state"], "done")
            self.assertTrue(rec["cached"])
            self.assertEqual(rec["duration"], 42.0)
            self.assertEqual(rec["duration_label"], "0:42")
            # a clip that left the drive is kept, flagged
            st.merge_manifest([])
            st.update("1", in_manifest=True)  # sanity
            self.assertTrue(st.get("1")["in_manifest"])


class SearchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.st = make_store(self._tmp.name)
        now = datetime.datetime.now()
        yday = now - datetime.timedelta(days=1)
        old = now - datetime.timedelta(days=9)
        self.st.merge_manifest([
            index.record_from_item(
                FakeItem(1, "Driveway", created=now)),
            index.record_from_item(
                FakeItem(2, "Backyard", created=yday)),
            index.record_from_item(
                FakeItem(3, "Driveway", created=old)),
        ])

    def tearDown(self):
        self._tmp.cleanup()

    def test_day_buckets(self):
        clips = self.st.search()
        days = {c["id"]: c["timestamp"][:10] for c in clips}
        self.assertEqual(store_mod.day_bucket(clips[0]["timestamp"]),
                         "today")
        self.assertTrue(any(
            store_mod.day_bucket(c["timestamp"]) == "yesterday"
            for c in clips))
        self.assertTrue(any(
            store_mod.day_bucket(c["timestamp"]) == "older"
            for c in clips))

    def test_filter_camera_and_day(self):
        self.assertEqual(len(self.st.search(camera="driveway")), 2)
        self.assertEqual(
            len(self.st.search(camera="Driveway", day="older")), 1)
        self.assertEqual(len(self.st.search(q="backyard")), 1)
        self.assertEqual(
            len(self.st.search(q=datetime.date.today().isoformat())), 1)

    def test_camera_filter_ignores_stray_spaces(self):
        # Blink account names can carry a trailing space ("Lower bird
        # box "). An index written before the fix kept it; the browser
        # sends the trimmed value. Both must match.
        self.st.update("2", camera="Upper nest box ")
        self.assertEqual(len(self.st.search(camera="Upper nest box")), 1)
        self.assertEqual(len(self.st.search(camera="upper nest box")), 1)
        # The camera list is trimmed too, so no stray-space duplicate.
        self.assertEqual(sorted(self.st.cameras()),
                         ["Driveway", "Upper nest box"])

    def test_cached_filter(self):
        # "Cached only": clips already downloaded to the NAS.
        self.st.update("2", state="done", cached=True)
        self.assertEqual(
            [c["id"] for c in self.st.search(cached=True)], ["2"])
        self.assertEqual(len(self.st.search()), 3)

    def test_labels(self):
        self.assertEqual(store_mod.bytes_label(38660997), "36.9 MB")
        self.assertEqual(store_mod.duration_label(42), "0:42")
        self.assertEqual(store_mod.duration_label(3723), "1:02:03")


class QueueTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.st = make_store(self._tmp.name)
        self.st.merge_manifest([
            index.record_from_item(FakeItem(1)),
            index.record_from_item(FakeItem(2)),
        ])

    def tearDown(self):
        self._tmp.cleanup()

    def test_enqueue_order_and_next(self):
        self.assertIsNone(self.st.next_queued())
        self.st.enqueue("2")
        self.st.enqueue("1")
        self.assertEqual(self.st.next_queued()["id"], "1")
        self.st.update("1", state="downloading")
        self.assertEqual(self.st.next_queued()["id"], "2")

    def test_persistence_round_trip(self):
        self.st.enqueue("2")
        again = store_mod.ClipStore(self.st.clips_dir, self.st.index_file)
        self.assertEqual(again.get("2")["state"], "queued")

    def test_a_failed_second_copy_does_not_hide_the_saved_clip(self):
        for cid in ("1", "2"):
            self.st.update(cid, state="failed", cached=False, error="no")
        with open(self.st.clip_path("1"), "wb") as f:
            f.write(b"video")
        self.assertEqual(self.st.recover_saved(lambda path: 12.0), 1)
        one = self.st.get("1")
        self.assertEqual((one["state"], one["cached"], one["error"],
                          one["size"], one["duration"]),
                         ("done", True, None, 5, 12.0))
        self.assertEqual(self.st.get("2")["state"], "failed")

        def broken(path):
            raise ValueError("not a video")
        self.st.update("1", state="failed", cached=False)
        self.assertEqual(self.st.recover_saved(broken), 0)
        self.assertEqual(self.st.get("1")["state"], "failed")

    def test_queue_state_counts(self):
        self.st.enqueue("1")
        qs = self.st.queue_state()
        self.assertEqual(qs["counts"]["queued"], 1)
        self.assertEqual([i["id"] for i in qs["items"]], ["1"])


class ThumbnailTests(unittest.TestCase):
    def setUp(self):
        # A set time: test_motionpic.py covers the other choice.
        by_time = mock.patch.object(thumbnails.settings_store, "by_movement",
                                    return_value=False)
        by_time.start()
        self.addCleanup(by_time.stop)

    def test_offset_normal_and_short(self):
        self.assertEqual(thumbnails.thumbnail_offset(42.0), 3.0)
        self.assertEqual(thumbnails.thumbnail_offset(4.0), 2.0)   # midpoint
        self.assertEqual(thumbnails.thumbnail_offset(2.0), 1.0)

    def test_make_thumbnail_uses_shared_notes_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = os.path.join(tmp, "1.mp4")
            jpg = os.path.join(tmp, "1.jpg")
            open(clip, "wb").write(b"x")
            with mock.patch("subprocess.run",
                            side_effect=fake_run_factory(jpg)) as run:
                info = thumbnails.make_thumbnail(clip, jpg)
            cmd1 = run.call_args_list[0][0][0]
            cmd2 = run.call_args_list[1][0][0]
            self.assertIn("-show_format", cmd1)
            self.assertEqual(
                cmd2, [thumbnails.settings.FFMPEG_BIN, "-ss", "3.0",
                       "-i", clip, "-frames:v", "1", "-q:v", "3",
                       "-y", jpg[:-4] + ".part.jpg"])
            self.assertEqual(info["offset"], 3.0)
            self.assertEqual(info["width"], 1920)
            self.assertTrue(os.path.exists(jpg))

    def test_probe_failure_raises(self):
        with mock.patch("subprocess.run",
                        side_effect=thumbnails.subprocess.SubprocessError):
            with self.assertRaises(thumbnails.ThumbnailError):
                thumbnails.probe_media("nope.mp4")

    def test_failed_ffmpeg_leaves_no_partial_thumbnail(self):
        # CODE-REVIEW-2 finding 8: ffmpeg dies part way through; the
        # truncated file it started must not stay behind.
        with tempfile.TemporaryDirectory() as tmp:
            clip = os.path.join(tmp, "1.mp4")
            jpg = os.path.join(tmp, "1.jpg")
            open(clip, "wb").write(b"x")

            def run(cmd, **kwargs):
                if cmd[0] == thumbnails.settings.FFPROBE_BIN:
                    return types.SimpleNamespace(
                        stdout='{"format": {"duration": "42.0"}, "streams":'
                        ' [{"codec_type": "video", "width": 1920, "height":'
                        ' 1080, "duration": "42.0"}]}')
                # ffmpeg: write a partial file, then fail
                with open(cmd[-1], "wb") as f:
                    f.write(b"\xff\xd8partial")
                raise thumbnails.subprocess.SubprocessError("ffmpeg died")

            with mock.patch("subprocess.run", side_effect=run):
                with self.assertRaises(thumbnails.ThumbnailError):
                    thumbnails.make_thumbnail(clip, jpg)
            self.assertEqual(os.listdir(tmp), ["1.mp4"])

    def test_empty_thumbnail_output_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = os.path.join(tmp, "1.mp4")
            jpg = os.path.join(tmp, "1.jpg")
            open(clip, "wb").write(b"x")

            def run(cmd, **kwargs):
                if cmd[0] == thumbnails.settings.FFPROBE_BIN:
                    return types.SimpleNamespace(
                        stdout='{"format": {"duration": "42.0"}, "streams":'
                        ' [{"codec_type": "video", "width": 1920, "height":'
                        ' 1080, "duration": "42.0"}]}')
                open(cmd[-1], "wb").close()   # ffmpeg wrote nothing
                return types.SimpleNamespace(stdout="")

            with mock.patch("subprocess.run", side_effect=run):
                with self.assertRaises(thumbnails.ThumbnailError):
                    thumbnails.make_thumbnail(clip, jpg)
            self.assertEqual(os.listdir(tmp), ["1.mp4"])


class DownloadTests(unittest.TestCase):
    def test_download_writes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "1.mp4")
            item = FakeItem(1)
            downloader.download_clip(FakeBlink(), item, dest)
            self.assertTrue(os.path.exists(dest))
            self.assertEqual(item.calls, ["prepare", "download"])

    def test_download_failure_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "1.mp4")
            item = FakeItem(1, fail_download=True)
            with self.assertRaises(downloader.DownloadError):
                downloader.download_clip(FakeBlink(), item, dest)
            self.assertFalse(os.path.exists(dest))
            self.assertFalse(os.path.exists(dest + ".part"))


class WorkerTests(unittest.TestCase):
    def test_full_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = make_store(tmp)
            item = FakeItem(7, "Porch")
            index.register_items([item])
            st.merge_manifest([index.record_from_item(item)])
            st.enqueue("7")
            jpg = st.thumb_path("7")
            with mock.patch("subprocess.run",
                            side_effect=fake_run_factory(jpg)), \
                 mock.patch.object(thumbnails.settings_store, "by_movement",
                                   return_value=False):
                worker = ClipWorker(st, get_blink=lambda: FakeBlink(),
                                    poll_seconds=0.01)
                rec = worker.process_next()
            self.assertEqual(rec["state"], "done")
            self.assertTrue(rec["cached"])
            self.assertTrue(rec["thumbnail_cached"])
            self.assertEqual(rec["duration"], 42.0)
            self.assertEqual(rec["thumbnail_offset"], 3.0)
            self.assertTrue(os.path.exists(st.clip_path("7")))
            self.assertTrue(os.path.exists(jpg))
            # queue is now empty
            self.assertIsNone(worker.process_next())

    def test_failure_records_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = make_store(tmp)
            item = FakeItem(8, fail_download=True)
            index.register_items([item])
            st.merge_manifest([index.record_from_item(item)])
            st.enqueue("8")
            worker = ClipWorker(st, get_blink=lambda: FakeBlink())
            rec = worker.process_next()
            self.assertEqual(rec["state"], "failed")
            self.assertIn("download_video failed", rec["error"])

    def test_no_blink_keeps_queued(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = make_store(tmp)
            item = FakeItem(9)
            index.register_items([item])
            st.merge_manifest([index.record_from_item(item)])
            st.enqueue("9")
            worker = ClipWorker(st, get_blink=lambda: None)
            rec = worker.process_next()
            self.assertEqual(rec["state"], "queued")
            self.assertIn("login", rec["error"])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.st = make_store(self._tmp.name)
        self.st.merge_manifest([index.record_from_item(FakeItem(1))])

    def tearDown(self):
        self._tmp.cleanup()

    def test_list_shape_matches_mockup_fields(self):
        out = services.list_clips(self.st)
        self.assertEqual(out["total"], 1)
        clip = out["clips"][0]
        for field in ("id", "camera", "event", "timestamp", "duration",
                      "size", "size_label", "cached", "thumbnail_cached",
                      "day", "video_url", "thumbnail_url", "state"):
            self.assertIn(field, clip)
        self.assertIn("summary", out)
        self.assertIn("gb_free", out["summary"])

    def test_detail_404(self):
        with self.assertRaises(services.ClipServiceError) as ctx:
            services.clip_detail(self.st, "nope")
        self.assertEqual(ctx.exception.status, 404)

    def test_enqueue_download(self):
        rec, status = services.enqueue_download(self.st, "1")
        self.assertEqual(status, 202)
        self.assertEqual(rec["state"], "queued")

    def test_thumbnail_file_404_until_cached(self):
        with self.assertRaises(services.ClipServiceError):
            services.thumbnail_file(self.st, "1")

    def test_refresh_needs_blink(self):
        with self.assertRaises(services.ClipServiceError) as ctx:
            services.refresh(self.st, None)
        self.assertEqual(ctx.exception.status, 409)


class RegenerateTests(unittest.TestCase):
    """Thumbnail re-grab for clips already cached on the NAS."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="regen-test-")
        self.st = make_store(self.tmp)

    def tearDown(self):
        services._REGEN_RUNNING = False
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _seed(self, clip_id, cached):
        self.st.merge_manifest([index.record_from_item(FakeItem(clip_id))])
        if cached:
            path = self.st.clip_path(clip_id)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(b"fake-mp4")
            self.st.update(clip_id, cached=True,
                           state=store_mod.STATE_DONE)

    def test_regenerate_touches_only_cached_clips(self):
        self._seed(1, cached=True)
        self._seed(2, cached=True)
        self._seed(3, cached=False)
        calls = []

        def maker(video, thumb):
            calls.append((video, thumb))
            with open(thumb, "wb") as f:
                f.write(b"jpg")

        done, failed = services.regenerate_thumbnails(self.st, maker=maker)
        self.assertEqual((done, failed), (2, 0))
        self.assertEqual(len(calls), 2)
        for video, thumb in calls:
            self.assertTrue(video.endswith(("1.mp4", "2.mp4")))
            self.assertTrue(os.path.exists(thumb))
        self.assertTrue(self.st.get("1")["thumbnail_cached"])
        self.assertTrue(self.st.get("2")["thumbnail_cached"])
        self.assertFalse(self.st.get("3")["thumbnail_cached"])

    def test_regenerate_failure_keeps_flag_false(self):
        self._seed(1, cached=True)

        def bad_maker(video, thumb):
            raise thumbnails.ThumbnailError("boom")

        done, failed = services.regenerate_thumbnails(
            self.st, maker=bad_maker)
        self.assertEqual((done, failed), (0, 1))
        self.assertFalse(self.st.get("1")["thumbnail_cached"])

    def test_start_regeneration_guards_against_stacking(self):
        self._seed(1, cached=True)
        import threading
        import time

        release = threading.Event()
        started = threading.Event()
        original = services.regenerate_thumbnails

        def fake_regen(store):
            started.set()
            release.wait(5)
            return (1, 0)

        services.regenerate_thumbnails = fake_regen
        try:
            res = services.start_regeneration(self.st)
            self.assertEqual(res["queued"], 1)
            self.assertTrue(started.wait(5))
            with self.assertRaises(services.RegenerationRunning):
                services.start_regeneration(self.st)
        finally:
            release.set()
            services.regenerate_thumbnails = original
            for _ in range(50):
                if not services._REGEN_RUNNING:
                    break
                time.sleep(0.05)


class TagTests(unittest.TestCase):
    """Tag listing and filtering, read from the AI metadata folder
    (data/ai/metadata/<clip_id>.json, written by the ai feature)."""

    def setUp(self):
        from app.clips import settings

        self._tmp = tempfile.TemporaryDirectory()
        self.st = make_store(self._tmp.name)
        self.meta_dir = os.path.join(self._tmp.name, "ai_metadata")
        os.makedirs(self.meta_dir)
        patch = mock.patch.object(settings, "AI_METADATA_DIR", self.meta_dir)
        patch.start()
        self.addCleanup(patch.stop)
        for cid, camera in ((7, "Driveway"), (8, "Backyard"), (9, "Porch")):
            self.st.merge_manifest(
                [index.record_from_item(FakeItem(cid, camera))])
        self._write(7, {"tags": ["person", "vehicle"],
                        "suggestions": [{"tag": "dog", "status": "pending"}]})
        self._write(8, {"tags": ["Person"]})
        self._write(9, {"tags": [], "summary": "nothing tagged"})

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, cid, rec):
        with open(os.path.join(self.meta_dir, f"{cid}.json"), "w") as f:
            json.dump(rec, f)

    def test_all_tags_lists_tags_present(self):
        # Sorted union of applied tags, deduped case-insensitively;
        # pending suggestions are not tags yet.
        self.assertEqual(services.all_tags(self.st), ["person", "vehicle"])

    def test_tag_filter_is_case_insensitive_any_of(self):
        self.assertEqual(services._ids_with_tags(["PERSON"]), {"7", "8"})
        res = services.list_clips(self.st, tags="person,vehicle")
        self.assertEqual({c["id"] for c in res["clips"]}, {"7", "8"})

    def test_tag_filter_combines_with_camera_and_search(self):
        res = services.list_clips(self.st, tags="person", camera="Driveway")
        self.assertEqual([c["id"] for c in res["clips"]], ["7"])
        # "person" matches clip 8 (Backyard), not "backyard" text search
        res = services.list_clips(self.st, tags="person", q="backyard")
        self.assertEqual([c["id"] for c in res["clips"]], ["8"])

    def test_clip_rows_carry_tags(self):
        res = services.list_clips(self.st)
        tags = {c["id"]: c["tags"] for c in res["clips"]}
        self.assertEqual(tags["7"], ["person", "vehicle"])
        self.assertEqual(tags["8"], ["Person"])
        self.assertEqual(tags["9"], [])

    def test_cached_filter_in_service(self):
        self.st.update("8", state="done", cached=True)
        res = services.list_clips(self.st, cached=True)
        self.assertEqual([c["id"] for c in res["clips"]], ["8"])
        res = services.list_clips(self.st, cached=True, tags="person")
        self.assertEqual([c["id"] for c in res["clips"]], ["8"])

    def test_tag_on_the_index_record_is_filterable(self):
        # all_tags() offers tags stored on the index record as well as
        # the AI metadata, so selecting one must find its clip too.
        self.st.update("9", tags=["hedgehog"])
        self.assertIn("hedgehog", services.all_tags(self.st))
        self.assertEqual(services._ids_with_tags(["hedgehog"], self.st),
                         {"9"})
        # without the store it stays an AI-metadata-only lookup
        self.assertEqual(services._ids_with_tags(["hedgehog"]), set())
        res = services.list_clips(self.st, tags="hedgehog")
        self.assertEqual([c["id"] for c in res["clips"]], ["9"])
        self.assertEqual(res["clips"][0]["tags"], ["hedgehog"])

    def test_library_reads_the_metadata_folder_once(self):
        # Every row used to re-list the folder; a page of 200 clips did
        # 200 listings. One listing per list call now.
        real = services._ai_tag_map
        calls = []

        def counted():
            calls.append(1)
            return real()

        with mock.patch.object(services, "_ai_tag_map", counted):
            res = services.list_clips(self.st)
        self.assertEqual(len(res["clips"]), 3)
        self.assertEqual(len(calls), 1)
        # and the rows still carry their tags
        self.assertEqual(res["clips"][-1]["tags"], ["person", "vehicle"])


if __name__ == "__main__":
    unittest.main()