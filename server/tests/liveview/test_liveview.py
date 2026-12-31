"""Live view tests: the confirm loop, the recorder's start/stop and
the save-then-tag wiring, all mocked (no blinkpy, no ffmpeg, no Blink).

Run:  python -m pytest tests/liveview -q   (from server/, as the rest
of the suite runs in the container)
"""

import asyncio
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from app.liveview import CONFIRM_AFTER_S, CONFIRM_GRACE_S
from app.liveview.manager import (AudioViewer, Fmp4Viewer, LiveViewManager, MjpegViewer,
                      ProgramTables, Recorder,
                      RecordError)
from app.clips import store as clip_store


class ConfirmLoopTest(unittest.TestCase):
    """The one-shot 60 s / 10 s confirm state machine, pure and
    clock-driven: one "continue?" prompt, then the recording carries on."""

    def make(self, **kw):
        return Recorder("live1", "Cam", started=0.0, ffmpeg_bin="true", **kw)

    def test_recording_before_the_minute_is_up(self):
        rec = self.make()
        self.assertEqual(rec.tick(now=0.0), "recording")
        self.assertEqual(rec.tick(now=CONFIRM_AFTER_S - 1), "recording")
        self.assertFalse(rec.awaiting)

    def test_asks_to_continue_at_60s(self):
        rec = self.make()
        self.assertEqual(rec.tick(now=CONFIRM_AFTER_S), "awaiting")
        self.assertTrue(rec.awaiting)
        self.assertEqual(rec.deadline, CONFIRM_AFTER_S + CONFIRM_GRACE_S)

    def test_continue_closes_the_window_and_carries_on(self):
        rec = self.make()
        rec.tick(now=CONFIRM_AFTER_S)
        rec.continue_recording()
        self.assertFalse(rec.awaiting)
        self.assertIsNone(rec.deadline)
        # the recording carries on: the prompt is not shown again,
        # even well past the 60 s mark
        self.assertEqual(rec.tick(now=CONFIRM_AFTER_S + 2), "recording")
        self.assertEqual(rec.tick(now=CONFIRM_AFTER_S + CONFIRM_AFTER_S + 3),
                         "recording")
        # and the elapsed timer keeps counting from the original start
        self.assertEqual(rec.elapsed(now=CONFIRM_AFTER_S + CONFIRM_AFTER_S + 3),
                         int(CONFIRM_AFTER_S + CONFIRM_AFTER_S + 3))

    def test_no_click_within_the_grace_saves_itself(self):
        rec = self.make()
        rec.tick(now=CONFIRM_AFTER_S)
        self.assertEqual(rec.tick(now=CONFIRM_AFTER_S + CONFIRM_GRACE_S - 1),
                         "awaiting")
        self.assertEqual(rec.tick(now=CONFIRM_AFTER_S + CONFIRM_GRACE_S),
                         "expired")

    def test_elapsed(self):
        rec = self.make()
        self.assertEqual(rec.elapsed(now=41.9), 41)


class RecorderTest(unittest.TestCase):
    """start/feed/stop with a fake ffmpeg (cat: stdin to file)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "live1.mp4")

    def test_feed_writes_the_file_and_stop_moves_it_into_place(self):
        # a fake "ffmpeg": bash, whose last argument is the output
        # path; it just copies stdin to it
        fake = os.path.join(self.tmp, "fakeffmpeg")
        with open(fake, "w") as fh:
            fh.write("#!/usr/bin/env bash\ncat > \"${@: -1}\"\n")
        os.chmod(fake, 0o755)
        rec = Recorder("live1", "Cam", ffmpeg_bin=fake)
        rec.start(self.out)
        rec.feed(b"hello ")
        rec.feed(b"world")
        saved = rec.stop()
        self.assertIsNotNone(saved)
        self.assertEqual(saved["clip_id"], "live1")
        self.assertEqual(saved["path"], self.out)
        with open(self.out, "rb") as fh:
            self.assertEqual(fh.read(), b"hello world")
        self.assertFalse(os.path.exists(self.out + ".part.mp4"))

    def test_stop_with_nothing_written_returns_none(self):
        rec = Recorder("live1", "Cam", ffmpeg_bin="true")
        rec.start(self.out)
        self.assertIsNone(rec.stop())

    def test_feed_after_the_encoder_died_raises(self):
        # "true" exits at once; the pipe write then fails or the feed
        # is refused once stop() ran.
        rec = Recorder("live1", "Cam", ffmpeg_bin="true")
        rec.start(self.out)
        time.sleep(0.2)
        with self.assertRaises((RecordError, OSError, BrokenPipeError)):
            for _ in range(2000):
                rec.feed(b"x" * 65536)

    def test_new_recording_id_shape(self):
        from app.liveview.manager import new_recording_id
        cid = new_recording_id()
        self.assertTrue(cid.startswith("live"))
        self.assertTrue(clip_store.is_valid_clip_id(cid))


class SaveThenTagTest(unittest.TestCase):
    """A finished recording lands in the clip store, gets its
    thumbnail, share variant and AI tagging scheduled. Everything
    heavy is mocked."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = clip_store.ClipStore(self.tmp,
                                          os.path.join(self.tmp, "index.json"))
        self.calls = []

        self.manager = LiveViewManager(self.store)
        self.manager._session = {"camera_id": "1", "camera": "Cam",
                                 "state": "streaming",
                                 "started_at": time.time(), "token": 1}
        rec = Recorder("live9", "Cam", ffmpeg_bin="true")
        rec.path = os.path.join(self.tmp, "live9.mp4")
        rec.stop = mock.Mock(return_value={"clip_id": "live9",
                                           "path": rec.path, "size": 123})
        self.manager._recorder = rec

        self.tag_calls = []

        def fake_schedule(store, record):
            self.tag_calls.append(record)

        self.thumb_patch = mock.patch(
            "app.liveview.manager.thumbnails.make_thumbnail",
            return_value=None)
        self.share_patch = mock.patch(
            "app.liveview.manager.transcode.make_share_variant",
            return_value=None)
        self.tag_patch = mock.patch("app.ai.autotag.schedule",
                                    side_effect=fake_schedule)
        self.thumb_mock = self.thumb_patch.start()
        self.share_mock = self.share_patch.start()
        self.tag_mock = self.tag_patch.start()

    def tearDown(self):
        # Let its saving finish, or it calls the next test's stand-ins.
        if self.manager._save_thread is not None:
            self.manager._save_thread.join(30)
        self.thumb_patch.stop()
        self.share_patch.stop()
        self.tag_patch.stop()

    def test_record_stop_registers_thumbnail_tags(self):
        result = self.manager.record_stop()
        self.assertEqual(result["clip_id"], "live9")
        self.assertEqual(result["size"], 123)

        rec = self.store.get("live9")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["state"], "done")
        self.assertTrue(rec["cached"])
        self.assertFalse(rec["in_manifest"])
        self.assertEqual(rec["event"], "Live view")
        self.assertEqual(rec["source"], "live")

        # thumbnail + share variant + tagging ran (thread: wait for it)
        self.manager._save_thread.join(30)
        self.assertEqual(len(self.tag_calls), 1)
        self.assertEqual(self.tag_calls[0]["id"], "live9")
        self.thumb_mock.assert_called_once()
        self.share_mock.assert_called_once()
        # the store record now shows the cached thumbnail
        rec = self.store.get("live9")
        self.assertTrue(rec["thumbnail_cached"])

    def test_recording_needs_a_streaming_session(self):
        from app.liveview.manager import LiveViewError
        m2 = LiveViewManager(self.store)
        with self.assertRaises(LiveViewError):
            m2.record_start()

    def test_manifest_refresh_leaves_the_recording_alone(self):
        self.manager.record_stop()
        self.manager._recorder = None
        self.manager._process_saved = mock.Mock()
        rec2 = Recorder("live8", "Cam", ffmpeg_bin="true")
        rec2.path = os.path.join(self.tmp, "live8.mp4")
        rec2.stop = mock.Mock(return_value={"clip_id": "live8",
                                            "path": rec2.path, "size": 5})
        self.manager._recorder = rec2
        self.manager.record_stop()
        # a manifest refresh with unrelated clips keeps the recordings
        self.store.merge_manifest([{"id": "111", "camera": "Cam",
                                    "event": "Motion",
                                    "timestamp": "2026-12-30T10:00:00+00:00",
                                    "size": 10}])
        self.assertIsNotNone(self.store.get("live9"))
        self.assertFalse(self.store.get("live9")["in_manifest"])
        self.assertIn("111", [c["id"] for c in self.store.all_clips()])


class MjpegViewerTest(unittest.TestCase):
    """The frame splitter, with no ffmpeg: feed the reader thread
    through the queues directly."""

    def test_splitting_frames_and_newest_wins(self):
        v = MjpegViewer(ffmpeg_bin="true")
        v.proc = mock.Mock()
        v.proc.stdout.read1 = mock.Mock(side_effect=[
            b"\x00garbage" + b"\xff\xd8AAA\xff\xd9" + b"\xff\xd8BBB\xff\xd9",
            b"",
        ])
        v._closed = threading.Event()
        t = threading.Thread(target=v._read, daemon=True)
        t.start()
        t.join(timeout=5)
        frames = []
        while not v.out_q.empty():
            frames.append(v.out_q.get_nowait())
        self.assertIn(b"\xff\xd8AAA\xff\xd9", frames)
        self.assertIn(b"\xff\xd8BBB\xff\xd9", frames)

    def test_close_ends_the_stream(self):
        v = MjpegViewer(ffmpeg_bin="true")
        v.proc = mock.Mock()
        v.close()
        # next_frame gets the sentinel None promptly
        self.assertIsNone(v.next_frame(timeout=2))

    def test_close_kills_when_terminate_is_ignored(self):
        # an encoder that misses the SIGTERM must be killed, not left
        # running (the orphan leak this reaping fixes)
        v = MjpegViewer(ffmpeg_bin="true")
        v.proc = mock.Mock()
        v.proc.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 2), None]
        v.close()
        v.proc.terminate.assert_called_once()
        v.proc.kill.assert_called_once()
        self.assertEqual(v.proc.wait.call_count, 2)

    def test_close_no_kill_when_terminate_works(self):
        v = MjpegViewer(ffmpeg_bin="true")
        v.proc = mock.Mock()
        v.proc.wait.return_value = None
        v.close()
        v.proc.terminate.assert_called_once()
        v.proc.kill.assert_not_called()


def _fbox(typ, payload=b""):
    """Build one ISO-BMFF box: size, type, payload."""
    return (8 + len(payload)).to_bytes(4, "big") + typ + payload


class AudioViewerArgsTest(unittest.TestCase):
    """AudioViewer keeps only the AAC track, for the MSE <audio>
    player beside the MJPEG picture on iOS."""

    def test_audio_only_args(self):
        args = AudioViewer(ffmpeg_bin="ffmpeg")._ffmpeg_args()
        self.assertIn("-map", args)
        self.assertIn("0:a:0", args)
        self.assertNotIn("0:v:0", args)
        self.assertIn("-frag_duration", args)
        self.assertEqual(args[-3:], ["-f", "mp4", "pipe:1"])
        self.assertIn("pipe:1", args)

    def test_video_fmp4_args_have_no_map(self):
        self.assertNotIn("-map", Fmp4Viewer(ffmpeg_bin="ffmpeg")._ffmpeg_args())

    def test_picture_is_copied_and_sound_is_encoded(self):
        args = Fmp4Viewer(ffmpeg_bin="ffmpeg")._ffmpeg_args()
        self.assertEqual(args[args.index("-c:v") + 1], "copy")
        self.assertEqual(args[args.index("-c:a") + 1], "aac")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not available")
class ListeningSoundTest(unittest.TestCase):
    """The sound sent to a browser, through the real ffmpeg."""

    @classmethod
    def setUpClass(cls):
        # A picture with a very quiet tone, as the cameras send it.
        cls.ts = subprocess.run(
            ["ffmpeg", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc2=s=320x180:r=15",
             "-f", "lavfi", "-i", "sine=1000:r=16000",
             "-t", "4", "-af", "volume=-25dB",
             "-c:v", "libx264", "-preset", "ultrafast", "-g", "15",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "1",
             "-f", "mpegts", "pipe:1"], capture_output=True, check=True).stdout

    def _through(self, viewer_class):
        args = viewer_class(ffmpeg_bin="ffmpeg")._ffmpeg_args()
        return subprocess.run(args, input=self.ts, capture_output=True,
                              check=True).stdout

    @staticmethod
    def _mean_db(data):
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", "pipe:0", "-vn",
             "-af", "volumedetect", "-f", "null", "-"],
            input=data, capture_output=True).stderr.decode()
        return float(out.split("mean_volume:")[1].split()[0])

    def test_header_carries_the_aac_decoder_settings(self):
        """Without them Safari and Chrome refuse the whole stream, which
        was why live view had no sound. In the esds box the settings
        are the descriptor with tag 5."""
        for viewer_class in (AudioViewer, Fmp4Viewer):
            data = self._through(viewer_class)
            header = data[:data.index(b"moof")]
            esds = header[header.index(b"esds"):][:60]
            self.assertIn(b"\x05\x80\x80\x80", esds, viewer_class.__name__)

    def test_quiet_sound_is_made_louder(self):
        gain = self._mean_db(self._through(AudioViewer)) - self._mean_db(self.ts)
        self.assertGreater(gain, 18)


class ProgramTablesTest(unittest.TestCase):
    PAT = (b"\x47\x40\x00\x10\x00" + b"\x00\xb0\x0d\x00\x01\xc1\x00\x00"
           + b"\x00\x01\xf0\x20").ljust(188, b"\xff")  # program 1 at 0x1020
    PMT = b"\x47\x50\x20\x10\x00\x02".ljust(188, b"\xff")
    VIDEO = b"\x47\x41\x00\x10".ljust(188, b"\x00")

    def test_keeps_the_newest_tables_only(self):
        t = ProgramTables()
        self.assertIsNone(t.packets())
        t.feed(self.VIDEO + self.PAT + self.VIDEO)
        self.assertIsNone(t.packets())
        t.feed(self.PMT + self.VIDEO)
        self.assertEqual(t.packets(), self.PAT + self.PMT)

    def test_survives_odd_payloads(self):
        t = ProgramTables()
        for junk in (b"", b"\x47", b"ts-payload", b"\x00" * 400,
                     b"\x47\x40\x00\x30\xff".ljust(188, b"\xff"),
                     b"\x47\x40\x00\x10\xff".ljust(188, b"\xff")):
            t.feed(junk)
        self.assertIsNone(t.packets())


class Fmp4ViewerTest(unittest.TestCase):
    """The fMP4 box splitter and queue behaviour, with no ffmpeg."""

    def test_splitting_init_segment_and_fragments(self):
        v = Fmp4Viewer(ffmpeg_bin="true")
        v.proc = mock.Mock()
        ftyp = _fbox(b"ftyp", b"isom")
        moov = _fbox(b"moov", b"mvhd-data")
        moof1 = _fbox(b"moof", b"mfhd-1")
        mdat1 = _fbox(b"mdat", b"video-1")
        moof2 = _fbox(b"moof", b"mfhd-2")
        mdat2 = _fbox(b"mdat", b"video-2")
        v.proc.stdout.read1 = mock.Mock(side_effect=[
            ftyp + moov + moof1 + mdat1 + moof2 + mdat2,
            b"",
        ])
        v._closed = threading.Event()
        t = threading.Thread(target=v._read, daemon=True)
        t.start()
        t.join(timeout=5)
        # next_chunk hands out the init segment first, then one
        # chunk per moof+mdat, then the None sentinel
        self.assertEqual(v.next_chunk(timeout=1), ftyp + moov)
        self.assertEqual(v.next_chunk(timeout=1), moof1 + mdat1)
        self.assertEqual(v.next_chunk(timeout=1), moof2 + mdat2)
        self.assertIsNone(v.next_chunk(timeout=1))

    def test_init_wins_when_fragment_queues_during_a_wait(self):
        """_read sets the init segment before emitting the first
        fragment, but a next_chunk already blocked on the queue
        must still hand out the init segment first."""
        v = Fmp4Viewer(ffmpeg_bin="true")
        def produce():
            time.sleep(0.2)
            v._init_chunk = b"ftyp+moov"
            v._emit(b"fragment-1")
        threading.Thread(target=produce, daemon=True).start()
        self.assertEqual(v.next_chunk(timeout=0.05), b"ftyp+moov")
        self.assertEqual(v.next_chunk(timeout=1), b"fragment-1")

    def test_next_chunk_waits_through_a_quiet_queue(self):
        """ffmpeg probing takes seconds before the first box; a
        quiet queue must not end the stream early."""
        v = Fmp4Viewer(ffmpeg_bin="true")
        def late():
            time.sleep(0.3)
            v._emit(b"fragment-1")
        threading.Thread(target=late, daemon=True).start()
        self.assertEqual(v.next_chunk(timeout=0.05), b"fragment-1")

    def test_init_segment_precedes_queued_fragments(self):
        """A browser that sees a fragment before ftyp+moov rejects
        every append. The init segment must go first even when
        fragments queued up behind it."""
        v = Fmp4Viewer(ffmpeg_bin="true")
        v._emit(b"fragment-1")
        v._emit(b"fragment-2")
        v._init_chunk = b"ftyp+moov"
        self.assertEqual(v.next_chunk(timeout=1), b"ftyp+moov")
        self.assertEqual(v.next_chunk(timeout=1), b"fragment-1")
        self.assertEqual(v.next_chunk(timeout=1), b"fragment-2")

    def test_partial_box_waits_for_more_data(self):
        v = Fmp4Viewer(ffmpeg_bin="true")
        v.proc = mock.Mock()
        ftyp = _fbox(b"ftyp", b"isom")
        moov = _fbox(b"moov", b"part-1")
        # the first read stops mid-moov; the second completes it
        v.proc.stdout.read1 = mock.Mock(side_effect=[
            ftyp + moov[:-3],
            moov[-3:],
            b"",
        ])
        v._closed = threading.Event()
        t = threading.Thread(target=v._read, daemon=True)
        t.start()
        t.join(timeout=5)
        # the init segment is handed out only once moov is whole,
        # then the None sentinel
        self.assertEqual(v.next_chunk(timeout=1), ftyp + moov)
        self.assertIsNone(v.next_chunk(timeout=1))

    def test_corrupt_box_stops_the_reader(self):
        v = Fmp4Viewer(ffmpeg_bin="true")
        v.proc = mock.Mock()
        huge = (0xFFFFFFFF).to_bytes(4, "big") + b"ftyp"
        v.proc.stdout.read1 = mock.Mock(side_effect=[huge, b"more"])
        v._closed = threading.Event()
        t = threading.Thread(target=v._read, daemon=True)
        t.start()
        t.join(timeout=5)
        chunks = []
        while not v.out_q.empty():
            chunks.append(v.out_q.get_nowait())
        # nothing emitted, just the sentinel
        self.assertEqual(chunks, [None])

    def test_offer_drops_oldest_when_full(self):
        v = Fmp4Viewer(ffmpeg_bin="true")
        for i in range(32):
            v.offer(b"p%d" % i)
        v.offer(b"new")   # in_q is full: the oldest (p0) is dropped
        self.assertEqual(v.in_q.qsize(), 32)
        self.assertEqual(v.in_q.get_nowait(), b"p1")

    def test_box_parser(self):
        buf = _fbox(b"ftyp", b"isom") + _fbox(b"moov", b"x")
        box, typ, rest = Fmp4Viewer._box(buf)
        self.assertEqual(typ, b"ftyp")
        self.assertEqual(box, _fbox(b"ftyp", b"isom"))
        self.assertEqual(rest, _fbox(b"moov", b"x"))
        box, typ, rest = Fmp4Viewer._box(b"short")   # under 8 bytes
        self.assertIsNone(box)
        box, typ, rest = Fmp4Viewer._box(
            (0xFFFFFFFF).to_bytes(4, "big") + b"ftyp")   # impossible size
        self.assertEqual(box, "corrupt")


class ViewerFormatTest(unittest.TestCase):
    """subscribe_viewer builds the viewer the format asks for."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = clip_store.ClipStore(self.tmp,
                                          os.path.join(self.tmp, "index.json"))
        self.m = LiveViewManager(self.store)
        self.m._session = {"camera_id": "1", "camera": "Cam",
                           "state": "streaming", "started_at": time.time(),
                           "token": 7}
        self.m._viewers = []

    def test_fmp4_format_builds_an_fmp4_viewer(self):
        with mock.patch.object(Fmp4Viewer, "start", return_value=None), \
             mock.patch.object(MjpegViewer, "start", return_value=None):
            v = self.m.subscribe_viewer(fmt="fmp4")
        self.assertIsInstance(v, Fmp4Viewer)
        self.assertEqual(v.token, 7)

    def test_mjpeg_format_builds_an_mjpeg_viewer(self):
        with mock.patch.object(Fmp4Viewer, "start", return_value=None), \
             mock.patch.object(MjpegViewer, "start", return_value=None):
            v = self.m.subscribe_viewer()
        self.assertIsInstance(v, MjpegViewer)

    def test_audio_format_builds_an_audio_viewer(self):
        with mock.patch.object(AudioViewer, "start", return_value=None):
            v = self.m.subscribe_viewer(fmt="audio")
        self.assertIsInstance(v, AudioViewer)
        self.assertEqual(v.token, 7)


class _FakeViewer:
    """Stand-in for MjpegViewer: records offers and closes."""

    def __init__(self, token):
        self.token = token
        self.offered = []
        self.closed = False

    def offer(self, payload):
        self.offered.append(payload)

    def close(self):
        self.closed = True


class _FakeStream:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stop(self):
        pass


class _HangStream(_FakeStream):
    """A stream whose first payload never arrives."""

    def iter_mpegts(self):
        return _HangIter()


class _HangIter:
    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(30)
        return b"x"


class _YieldStream(_FakeStream):
    def __init__(self, payloads):
        self.payloads = payloads

    def iter_mpegts(self):
        return _YieldIter(self.payloads)


class _YieldIter:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.i = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.i < len(self.payloads):
            p = self.payloads[self.i]
            self.i += 1
            return p
        raise StopAsyncIteration


class SessionIsolationTest(unittest.TestCase):
    """Switching cameras: a new session must not inherit the old
    session's viewers, and the old session's payloads must never reach
    the new camera's pane. Also the connect timeout."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = clip_store.ClipStore(self.tmp,
                                          os.path.join(self.tmp, "index.json"))

    def _session(self, token, state="streaming"):
        m = LiveViewManager(self.store)
        m._session = {"camera_id": "1", "camera": "Cam", "state": state,
                      "started_at": time.time(), "token": token}
        return m

    def test_end_session_closes_only_its_own_viewers(self):
        m = self._session(1)
        old_viewer = _FakeViewer(1)
        new_viewer = _FakeViewer(2)
        m._viewers = [old_viewer, new_viewer]
        m._end_session(1, "stopped")
        self.assertTrue(old_viewer.closed)
        self.assertFalse(new_viewer.closed)
        self.assertNotIn(old_viewer, m._viewers)
        self.assertIn(new_viewer, m._viewers)

    def test_dispatch_feeds_only_current_token_viewers(self):
        m = self._session(2)
        current = _FakeViewer(2)
        stale = _FakeViewer(1)
        m._viewers = [current, stale]
        m._recorder = None
        m._dispatch(b"payload")
        self.assertEqual(current.offered, [b"payload"])
        self.assertEqual(stale.offered, [])

    def test_stop_closes_only_current_token_viewers(self):
        m = self._session(2)
        current = _FakeViewer(2)
        stale = _FakeViewer(1)
        m._viewers = [current, stale]
        m.stop()
        self.assertTrue(current.closed)
        self.assertFalse(stale.closed)
        self.assertNotIn(current, m._viewers)
        self.assertIn(stale, m._viewers)

    def test_subscribe_viewer_tags_the_session_token(self):
        m = self._session(3)
        with mock.patch("app.liveview.manager.clip_settings.FFMPEG_BIN",
                        "true"):
            v = m.subscribe_viewer()
        self.assertEqual(v.token, 3)
        self.assertIn(v, m._viewers)
        m.unsubscribe_viewer(v)

    def test_subscribe_viewer_drops_viewer_when_encoder_fails(self):
        # if the encoder cannot start, the half-made viewer must not
        # be left in the list (it would never produce a frame)
        m = self._session(4)
        with mock.patch("app.liveview.manager.MjpegViewer.start",
                        side_effect=OSError("no ffmpeg")):
            with self.assertRaises(OSError):
                m.subscribe_viewer()
        self.assertEqual(m._viewers, [])

    def test_offer_to_a_not_yet_started_viewer_is_safe(self):
        # a viewer is appended to the list before its threads start;
        # a payload arriving in that window must not raise. (It used to
        # crash the whole session when offer() touched an attribute
        # that start() had not set yet.)
        m = self._session(5)
        v = MjpegViewer(ffmpeg_bin="true")
        v.token = 5
        m._viewers = [v]
        m._recorder = None
        m._dispatch(b"payload")   # must not raise
        self.assertEqual(v.in_q.get_nowait(), b"payload")

    def test_connect_timeout_when_first_payload_hangs(self):
        from app.liveview import manager as mgr
        from app.liveview.manager import LiveViewError
        fake_cam = mock.Mock()
        fake_cam.camera_id = "1"
        fake_cam.init_livestream = mock.AsyncMock(return_value=_HangStream())
        fake_blink = mock.Mock()
        fake_blink.cameras = {"1": fake_cam}
        fake_bc = mock.Mock()
        fake_bc.session.blink = fake_blink

        m = self._session(1, state="connecting")
        with mock.patch.object(mgr, "blink_client", fake_bc), \
                mock.patch.object(mgr, "CONNECT_TIMEOUT_S", 0.2):
            with self.assertRaises(LiveViewError):
                asyncio.run(m._session_main("1", 1))

    def test_first_payload_makes_it_streaming(self):
        from app.liveview import manager as mgr
        fake_cam = mock.Mock()
        fake_cam.camera_id = "1"
        fake_cam.init_livestream = mock.AsyncMock(
            return_value=_YieldStream([b"a", b"b"]))
        fake_blink = mock.Mock()
        fake_blink.cameras = {"1": fake_cam}
        fake_bc = mock.Mock()
        fake_bc.session.blink = fake_blink

        m = self._session(1, state="connecting")
        states = []
        dispatched = []

        def fake_dispatch(payload):
            dispatched.append(payload)
            states.append(m._session.get("state"))

        m._dispatch = fake_dispatch
        with mock.patch.object(mgr, "blink_client", fake_bc), \
                mock.patch.object(mgr, "CONNECT_TIMEOUT_S", 1.0):
            asyncio.run(m._session_main("1", 1))
        self.assertEqual(dispatched, [b"a", b"b"])
        self.assertEqual(states[0], "streaming")


if __name__ == "__main__":
    unittest.main()