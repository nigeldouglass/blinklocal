"""The live view session manager and its two ffmpeg consumers.

One session at a time (Blink only allows one live view per camera
anyway, and the pane is a single player). The session coroutine runs
on the blink loop via blinkloop.run_sync; everything else (HTTP
threads, the recorder's watchdog) is plain threads talking to it
through the lock and the stop event.
"""

import asyncio
import datetime as dt
import logging
import os
import queue
import subprocess
import threading
import time

from .. import blink_client, blinkloop
from ..clips import settings as clip_settings
from ..clips import thumbnails, transcode

log = logging.getLogger("blinklocal.liveview")

# A stalled stream is force-stopped after this long without a payload.
STALL_TIMEOUT_S = 90.0
# The camera must open its stream (and the relay must send its first
# payload) within this long of the start, or the session ends with a
# clear error the pane can offer a retry for.
CONNECT_TIMEOUT_S = 20.0
# Recording: CONFIRM_AFTER_S in, the recorder shows one "continue?"
# prompt and waits CONFIRM_GRACE_S for an answer. A Continue lets the
# recording carry on (the elapsed timer keeps counting, no further
# prompts); no answer in the grace saves it.
CONFIRM_AFTER_S = 60.0
CONFIRM_GRACE_S = 10.0

# Sound for live listening. The cameras send it very quiet (recordings
# average -30 to -46 dB), so it is raised by a fixed amount and a
# limiter stops a shout or a bang near the camera from distorting.
# The low cut drops wind and handling rumble, which phone speakers
# can't play but which would use up the limiter's headroom. A fixed
# gain adds no delay and doesn't pump hiss up in silences, unlike
# dynaudnorm or loudnorm. aresample fills lost packets with silence so
# the browser's timeline has no holes in it. Recordings don't use this:
# they keep the camera's own sound.
LISTEN_FILTER = ("aresample=async=1,highpass=f=120,volume=24dB,"
                 "alimiter=limit=0.8:level=0")
# Encoded, not copied: with a stream copy, empty_moov writes the header
# before ffmpeg has seen an audio frame, so the AAC decoder settings
# are missing from it and Safari refuses the whole stream.
LISTEN_ARGS = ["-af", LISTEN_FILTER, "-c:a", "aac", "-b:a", "48k",
               "-ar", "16000", "-ac", "1"]


class LiveViewError(Exception):
    """A live view request that cannot be served right now."""


class RecordError(Exception):
    """The recording encoder died or produced nothing usable."""


def _now():
    return dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


def new_recording_id():
    """A clip id for a live recording: "live" + local clock. The
    clip store's id pattern allows it, and it cannot clash with the
    numeric Blink media ids."""
    return "live" + time.strftime("%Y%m%dT%H%M%S", time.localtime())


class Recorder:
    """TS in on stdin, MP4 out: one ffmpeg per recording.

    The confirm state machine lives here so it can be tested without
    a stream: tick() is a pure state machine over the clock (recording
    -> one "awaiting" prompt CONFIRM_AFTER_S in -> expired after the
    grace if unanswered; a Continue lets it record on with no further
    prompts).
    """

    def __init__(self, clip_id, camera, started=None,
                 ffmpeg_bin=None, confirm_after=CONFIRM_AFTER_S,
                 confirm_grace=CONFIRM_GRACE_S):
        self.clip_id = clip_id
        self.camera = camera
        self.started_at = time.time() if started is None else started
        self.ffmpeg_bin = ffmpeg_bin or clip_settings.FFMPEG_BIN
        self.confirm_after = confirm_after
        self.confirm_grace = confirm_grace
        self.awaiting = False
        self.deadline = None
        # The "continue?" prompt is shown once: once it has been shown
        # tick() never re-enters "awaiting".
        self.asked = False
        self.proc = None
        self.path = None
        self.tmp_path = None
        self._t0 = None

    def start(self, out_path):
        self.tmp_path = out_path + ".part.mp4"
        self.path = out_path
        self._t0 = time.time()
        self.proc = subprocess.Popen(
            [self.ffmpeg_bin, "-hide_banner", "-loglevel", "error",
             "-y", "-analyzeduration", "0", "-probesize", "1000000",
             "-f", "mpegts", "-i", "pipe:0",
             "-c:v", "libx264", "-preset", "veryfast", "-g", "30",
             "-pix_fmt", "yuv420p",
             "-c:a", "copy", "-bsf:a", "aac_adtstoasc",
             "-movflags", "+faststart", self.tmp_path],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)

    def feed(self, payload):
        """One MPEG-TS payload to the encoder. Raises RecordError if
        the encoder is gone (the caller stops the recording)."""
        if self.proc is None or self.proc.stdin is None:
            raise RecordError("recording not started")
        try:
            self.proc.stdin.write(payload)
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise RecordError(f"encoder stopped: {exc}") from exc

    def tick(self, now=None):
        """The confirm state machine. Returns "recording",
        "awaiting" or "expired". The "continue?" prompt is shown once,
        CONFIRM_AFTER_S in. After a Continue the recording carries on
        with no further prompts (asked stays set); after the grace with
        no Continue it expires and is saved."""
        now = now if now is not None else time.time()
        if self.awaiting:
            if now >= self.deadline:
                return "expired"
            return "awaiting"
        if not self.asked and now - self.started_at >= self.confirm_after:
            self.asked = True
            self.awaiting = True
            self.deadline = now + self.confirm_grace
            return "awaiting"
        return "recording"

    def continue_recording(self):
        """A "Continue" click: the grace window closes and the
        recording carries on. Nothing resets: the elapsed timer keeps
        counting up from the original start and the prompt is not shown
        again."""
        self.awaiting = False
        self.deadline = None

    def elapsed(self, now=None):
        return int((now if now is not None else time.time()) - self.started_at)

    def stop(self):
        """Close the encoder and move the .part into place. Returns
        {"clip_id", "path", "size"} or None when nothing usable was
        written. Never raises for a dead encoder: a recording that
        was stopped by the app should still keep its bytes."""
        proc, self.proc = self.proc, None
        if proc is not None and proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        try:
            size = os.path.getsize(self.tmp_path)
        except OSError:
            size = 0
        if not size:
            return None
        os.replace(self.tmp_path, self.path)
        duration = int(time.time() - getattr(self, "_t0", time.time()))
        return {"clip_id": self.clip_id, "path": self.path, "size": size,
                "duration": duration}


class MjpegViewer:
    """One browser connection: TS in, JPEG frames out.

    Its own ffmpeg decodes the pipe (-vf fps=10 caps the work); a
    pump thread moves payloads in and a reader thread splits the
    image2pipe stdout on JPEG markers. Frames queue at most a few
    deep: a slow browser gets the newest frame, not a backlog.
    """

    _SOI = b"\xff\xd8"
    _EOI = b"\xff\xd9"

    def __init__(self, ffmpeg_bin=None):
        self.ffmpeg_bin = ffmpeg_bin or clip_settings.FFMPEG_BIN
        self.in_q = queue.Queue(maxsize=32)
        self.out_q = queue.Queue(maxsize=4)
        self.proc = None
        self.token = None    # the session this viewer belongs to
        self._threads = []
        self._closed = threading.Event()

    def start(self):
        # -analyzeduration/-probesize keep ffmpeg from waiting for a
        # huge probe before it decodes anything: with the defaults it
        # held the whole input until EOF, then dumped it in bursts
        # (the choppy play-pause picture). -fflags nobuffer is NOT
        # used: it breaks the mpegts probe outright.
        #
        # probesize must be larger than the gap between PAT/PMT
        # packets: Blink repeats the PAT only about every 5 s, and the
        # stream runs at roughly 100 KB/s, so a 100 KB probe (~1 s of
        # data) often contains no PAT at all and ffmpeg exits with
        # "does not contain any stream" - fatal for a viewer that joins
        # mid-stream. 1 MB (~10 s) guarantees at least one PAT is in
        # the probe window; ffmpeg still locks on and starts decoding
        # as soon as it sees one, so this does not delay the first frame.
        self.proc = subprocess.Popen(
            [self.ffmpeg_bin, "-hide_banner", "-loglevel", "error",
             "-analyzeduration", "0", "-probesize", "1000000",
             "-f", "mpegts", "-i", "pipe:0",
             "-vf", "fps=10", "-an", "-f", "image2pipe",
             "-vcodec", "mjpeg", "-q:v", "6", "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL)
        self._threads = [
            threading.Thread(target=self._pump, daemon=True,
                             name="liveview-viewer-in"),
            threading.Thread(target=self._read, daemon=True,
                             name="liveview-viewer-out"),
        ]
        for t in self._threads:
            t.start()

    def offer(self, payload):
        """Hand one MPEG-TS payload to the encoder (dropped when the
        encoder is too far behind)."""
        if self._closed.is_set():
            return
        try:
            self.in_q.put_nowait(payload)
        except queue.Full:
            try:
                self.in_q.get_nowait()
            except queue.Empty:
                pass
            try:
                self.in_q.put_nowait(payload)
            except queue.Full:
                pass

    def _pump(self):
        proc = self.proc
        while not self._closed.is_set():
            try:
                payload = self.in_q.get(timeout=1.0)
            except queue.Empty:
                continue
            if payload is None:  # sentinel
                break
            try:
                proc.stdin.write(payload)
                # Flush every payload: without this the 8 KB BufferedWriter
                # only pushes to ffmpeg once it fills (~8 KB, every ~78 ms at
                # this bit-rate), so the encoder gets its input in bursts and
                # delivers frames in bursts too.
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                break
        try:
            proc.stdin.close()
        except OSError:
            pass

    def _read(self):
        """Split the JPEG stream into frames."""
        proc = self.proc
        buf = b""
        while not self._closed.is_set():
            try:
                # read1, not read: hand back whatever JPEG bytes have arrived
                # instead of blocking for a full 64 KB block, so a frame is
                # delivered the moment the encoder produces it.
                chunk = proc.stdout.read1(65536)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            buf += chunk
            while True:
                start = buf.find(self._SOI)
                if start < 0:
                    buf = buf[-2:]
                    break
                end = buf.find(self._EOI, start + 2)
                if end < 0:
                    buf = buf[start:]
                    break
                frame = buf[start:end + 2]
                buf = buf[end + 2:]
                try:
                    self.out_q.put_nowait(frame)
                except queue.Full:
                    # newest frame wins for a slow viewer
                    try:
                        self.out_q.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        self.out_q.put_nowait(frame)
                    except queue.Full:
                        pass
        self._done()

    def _done(self):
        """The encoder is gone: end the viewer stream."""
        try:
            self.out_q.put_nowait(None)
        except queue.Full:
            pass

    def next_frame(self, timeout=15.0):
        """The next JPEG frame, or None when the stream is over."""
        try:
            return self.out_q.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self.in_q.put_nowait(None)
        except queue.Full:
            pass
        proc = self.proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
            # Make sure the encoder actually goes away: terminate, give it a
            # moment, then kill. The Recorder does the same. Without this an
            # encoder that misses the SIGTERM, or is blocked on a full pipe,
            # is left running and piles up over the life of the container.
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass


class Fmp4Viewer:
    """One browser connection: MPEG-TS in, fragmented MP4 out.

    The same shape as MjpegViewer but it carries sound. ffmpeg
    remuxes the TS to a fragmented MP4: the picture by stream copy,
    the sound encoded again louder (see LISTEN_ARGS), and the reader thread splits the output on box boundaries, so
    every chunk handed to the browser is a whole fragment: the init
    segment (ftyp+moov) first, then one moof+mdat per chunk. MSE
    parses each appendBuffer on its own, so a chunk that ends
    mid-box would be dropped; framing on boxes avoids that.

    -frag_duration closes a fragment every second even between the
    source's sparse keyframes (Blink sends one about every four
    seconds), which keeps the player's latency near a second instead
    of waiting for a keyframe.
    """

    # A box claiming to be larger than this is corrupt; stop rather
    # than buffer it forever.
    _MAX_BOX = 64 * 1024 * 1024

    def __init__(self, ffmpeg_bin=None):
        self.ffmpeg_bin = ffmpeg_bin or clip_settings.FFMPEG_BIN
        self.in_q = queue.Queue(maxsize=32)
        self.out_q = queue.Queue(maxsize=4)
        self.proc = None
        self.token = None    # the session this viewer belongs to
        self._threads = []
        self._closed = threading.Event()
        self._init_chunk = None  # ftyp+moov, held back for next_chunk
        self._pending = None     # a fragment that beat the init segment

    def _ffmpeg_args(self):
        # empty_moov plus default_base_moof plus frag_keyframe emit a
        # playable fMP4 with no file trailer, and -frag_duration
        # 1000000 (microseconds) closes a fragment every second
        # mid-GOP.
        return [self.ffmpeg_bin, "-hide_banner", "-loglevel", "error",
                "-analyzeduration", "0", "-probesize", "1000000",
                "-f", "mpegts", "-i", "pipe:0",
                "-c:v", "copy", *LISTEN_ARGS,
                "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
                "-frag_duration", "1000000",
                "-f", "mp4", "pipe:1"]

    def start(self):
        self.proc = subprocess.Popen(
            self._ffmpeg_args(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL)
        self._threads = [
            threading.Thread(target=self._pump, daemon=True,
                             name="liveview-fmp4-in"),
            threading.Thread(target=self._read, daemon=True,
                             name="liveview-fmp4-out"),
        ]
        for t in self._threads:
            t.start()

    def offer(self, payload):
        if self._closed.is_set():
            return
        try:
            self.in_q.put_nowait(payload)
        except queue.Full:
            # A slow browser must not back the whole session up: drop
            # the oldest TS and keep the newest.
            try:
                self.in_q.get_nowait()
            except queue.Empty:
                pass
            try:
                self.in_q.put_nowait(payload)
            except queue.Full:
                pass

    def _pump(self):
        proc = self.proc
        while not self._closed.is_set():
            try:
                payload = self.in_q.get(timeout=1.0)
            except queue.Empty:
                continue
            if payload is None:
                break
            try:
                proc.stdin.write(payload)
                # Flush every payload: the 8 KB BufferedWriter would
                # otherwise hand ffmpeg data only in ~8 KB batches
                # (~78 ms at this bitrate), which is audible lag.
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                break
        try:
            proc.stdin.close()
        except OSError:
            pass

    @staticmethod
    def _box(buf):
        """Parse one ISO-BMFF box off the front of buf. Returns
        (box_bytes, type, rest), or (None, None, buf) when the next
        box has not fully arrived, or ("corrupt", None, buf) when a
        box claims an impossible size."""
        if len(buf) < 8:
            return None, None, buf
        size = int.from_bytes(buf[0:4], "big")
        typ = buf[4:8]
        header = 8
        if size == 1:
            if len(buf) < 16:
                return None, None, buf
            size = int.from_bytes(buf[8:16], "big")
            header = 16
        elif size == 0:
            return None, None, buf  # runs to end of file: not here
        if size > Fmp4Viewer._MAX_BOX:
            return "corrupt", None, buf
        if size < header or len(buf) < size:
            return None, None, buf
        return buf[:size], typ, buf[size:]

    def _read(self):
        proc = self.proc
        buf = b""
        init_buf = b""
        init_done = False
        frag_buf = b""
        broken = False
        while not self._closed.is_set() and not broken:
            try:
                # read1, not read: a blocking read waits for a full
                # 64 KB block, which batches the fragments.
                chunk = proc.stdout.read1(65536)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            buf += chunk
            while not broken:
                box, typ, rest = self._box(buf)
                if box is None:
                    break  # need more data
                if box == "corrupt":
                    broken = True
                    break
                buf = rest
                if not init_done:
                    init_buf += box
                    if typ == b"moov":
                        # Hold the init segment aside: it must reach
                        # the browser first, every time, so it never
                        # goes through the drop-oldest queue.
                        self._init_chunk = init_buf
                        init_buf = b""
                        init_done = True
                elif typ == b"moof":
                    frag_buf = box
                elif typ == b"mdat":
                    frag_buf += box
                    self._emit(frag_buf)
                    frag_buf = b""
        self._done()

    def _emit(self, chunk):
        if self._closed.is_set():
            return
        try:
            self.out_q.put_nowait(chunk)
        except queue.Full:
            # Live: the newest fragment matters, the oldest does not.
            try:
                self.out_q.get_nowait()
            except queue.Empty:
                pass
            try:
                self.out_q.put_nowait(chunk)
            except queue.Full:
                pass

    def _done(self):
        try:
            self.out_q.put_nowait(None)
        except queue.Full:
            pass

    def next_chunk(self, timeout=15.0):
        """The next fMP4 chunk (init segment, then a fragment), or
        None when the stream is over. The init segment is delivered
        first, ahead of any fragment that queued up behind it, so a
        browser never sees a fragment before ftyp+moov. A quiet
        queue is not the end of the stream: ffmpeg can take a while
        to probe the TS before the first box, so wait through
        timeouts until the None sentinel or close()."""
        while not self._closed.is_set():
            if self._pending is not None:
                chunk = self._pending
                self._pending = None
                return chunk
            if self._init_chunk is not None:
                chunk = self._init_chunk
                self._init_chunk = None
                return chunk
            try:
                # Poll in short slices: a fragment can land while
                # waiting, and the init segment must still win.
                got = self.out_q.get(timeout=min(timeout, 0.05))
            except queue.Empty:
                continue
            if self._init_chunk is not None:
                self._pending = got
                chunk = self._init_chunk
                self._init_chunk = None
                return chunk
            return got
        return None

    def close(self):
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self.in_q.put_nowait(None)
        except queue.Full:
            pass
        proc = self.proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
            # Terminate, give it a moment, then kill: an encoder that
            # misses the SIGTERM must not be left running (the same
            # reaping the Recorder and MjpegViewer do).
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass


class AudioViewer(Fmp4Viewer):
    """One browser connection, audio only, for the MJPEG picture path.

    The same fragmented MP4 shape as Fmp4Viewer, but with only the
    sound. It feeds an <audio> element over MSE, which is how sound
    reaches iOS Safari: the MJPEG <img> carries none. It is started by
    the sound button, from the same session as the picture, so the two
    stay roughly together.
    """

    def __init__(self, ffmpeg_bin=None):
        super().__init__(ffmpeg_bin)
        # Sound packets are small and a lost one is heard, so hold
        # more than the picture viewers do before dropping any.
        self.in_q = queue.Queue(maxsize=512)
        self.out_q = queue.Queue(maxsize=64)

    def _ffmpeg_args(self):
        # Half a second of analysis is plenty for sound. The picture
        # viewers' settings read a whole megabyte first, which held
        # the sound back for 5 to 12 seconds after the tap.
        return [self.ffmpeg_bin, "-hide_banner", "-loglevel", "error",
                "-analyzeduration", "500000", "-probesize", "1000000",
                "-f", "mpegts", "-i", "pipe:0",
                "-map", "0:a:0", *LISTEN_ARGS,
                "-movflags", "+empty_moov+default_base_moof",
                "-frag_duration", "250000", "-flush_packets", "1",
                "-f", "mp4", "pipe:1"]


class ProgramTables:
    """The newest PAT and PMT packets of an MPEG-TS stream.

    Blink repeats them only about every 5 seconds, and a decoder can't
    start without them. Handing the last ones to a listener that joins
    part-way saves it that wait.
    """

    def __init__(self):
        self._pat = None
        self._pmt = None
        self._pmt_pid = None

    def feed(self, payload):
        for i in range(0, len(payload) - 187, 188):
            if payload[i] != 0x47:
                return  # not packet-aligned: leave it to ffmpeg
            if not payload[i + 1] & 0x40:
                continue  # not the start of a table
            pid = (payload[i + 1] & 0x1F) << 8 | payload[i + 2]
            if pid == 0:
                packet = payload[i:i + 188]
                pmt_pid = self._first_program(packet)
                if pmt_pid is not None:
                    if pmt_pid != self._pmt_pid:
                        self._pmt = None
                    self._pat, self._pmt_pid = packet, pmt_pid
            elif pid == self._pmt_pid:
                self._pmt = payload[i:i + 188]

    @staticmethod
    def _first_program(packet):
        """The PMT's packet id, read out of a PAT packet."""
        at = 4
        if packet[3] & 0x20:  # adaptation field
            at += 1 + packet[4]
        if at >= 188:
            return None
        at += 1 + packet[at] + 8  # pointer field, then the table header
        while at + 4 <= 188:
            program = packet[at] << 8 | packet[at + 1]
            pid = (packet[at + 2] & 0x1F) << 8 | packet[at + 3]
            if program == 0xFFFF:
                return None
            if program:  # 0 is the network table, not a program
                return pid
            at += 4
        return None

    def packets(self):
        """PAT then PMT, or None until both have been seen."""
        if self._pat is None or self._pmt is None:
            return None
        return bytes(self._pat) + bytes(self._pmt)


class LiveViewManager:
    """Start/stop the one session, fan payloads out, run the recorder
    and save recordings into the clip pipeline."""

    def __init__(self, clip_store):
        self.store = clip_store
        self._lock = threading.RLock()
        self._session = None          # dict: camera_id, camera, state, started_at
        self._stream = None           # BlinkLiveStream while streaming
        self._stop = threading.Event()
        self._thread = None
        self._viewers = []
        self._recorder = None
        self._last_payload = 0.0
        self._tables = ProgramTables()
        self._session_token = 0
        self._save_thread = None
        self._last_saved = None   # the newest saved recording, for the UI

    # ---------------- status ----------------

    def has_session(self):
        """True while a live view is connecting or streaming."""
        with self._lock:
            return bool(self._session and self._session.get("state")
                        in ("connecting", "streaming"))

    def status(self):
        with self._lock:
            session = dict(self._session) if self._session else None
            rec = self._recorder
            recording = None
            if rec is not None:
                recording = {
                    "recording": True,
                    "clip_id": rec.clip_id,
                    "elapsed": rec.elapsed(),
                    "awaiting_confirm": rec.awaiting,
                    "seconds_left": (
                        max(0, int(rec.deadline - time.time()))
                        if rec.awaiting else None),
                }
            if session:
                session.pop("token", None)
                session.pop("holders", None)
                session.pop("ending", None)
                session["elapsed"] = int(time.time() - session["started_at"])
            return {"session": session, "recording": recording,
                    "last_saved": self._last_saved}

    # ---------------- session ----------------

    def start(self, camera_id, holder="app", only_if_free=False):
        """Open the session for a camera. Another camera's session is
        stopped first (a recording it holds is saved), or refused with
        only_if_free. Re-starting the same camera returns the running
        session. holder is who wants it open (see release)."""
        camera_id = str(camera_id)
        cameras = blink_client.session.camera_list()
        match = [c for c in cameras if str(c.get("camera_id")) == camera_id]
        if not match:
            raise LiveViewError(f"camera {camera_id} not on the account")
        name = match[0].get("name") or camera_id

        with self._lock:
            if self._session and self._session.get("camera_id") == camera_id \
                    and self._open_locked():
                self._session["holders"].add(holder)
                return self.status()
            if only_if_free and self._open_locked():
                raise LiveViewError("another camera is being watched")
            old_thread = self._thread
            if self._session:
                self._stop_locked()
        # Let the old session finish before opening the new one: Blink
        # serves a single live view per camera at a time, and the old
        # session's cleanup must not touch the new session's viewers.
        # The join is outside the lock because the session thread needs
        # the lock to end itself; holding it across the join froze the
        # whole blink loop (the stall on camera switch).
        if old_thread is not None and old_thread.is_alive() \
                and old_thread is not threading.current_thread():
            old_thread.join(timeout=10)
        with self._lock:
            self._stop.clear()
            self._session_token += 1
            self._tables = ProgramTables()
            token = self._session_token
            self._session = {
                "camera_id": camera_id, "camera": name,
                "state": "connecting", "started_at": time.time(),
                "token": token, "error": None, "holders": {holder},
            }
            self._thread = threading.Thread(
                target=self._run, args=(camera_id, token),
                daemon=True, name="liveview")
            self._thread.start()
        return self.status()

    # Apple Home shares the session with the app through these.

    def _open_locked(self):
        """A session that is on and has not been told to stop."""
        return self.has_session() and not self._session.get("ending")

    def start_shared(self, camera_id, holder):
        """Join this camera's session, or open it if nothing is on.
        Never replaces another camera's. Returns the session's token."""
        with self._lock:
            if self._open_locked() and self._session["camera_id"] == str(camera_id):
                self._session["holders"].add(holder)
                return self._session["token"]
        self.start(camera_id, holder, only_if_free=True)
        with self._lock:
            if self._session and self._session["camera_id"] == str(camera_id):
                return self._session["token"]
        raise LiveViewError("another camera is being watched")

    def session_info(self, token):
        """{"state", "error"} of that session, or None once another has
        taken its place."""
        with self._lock:
            session = self._session
            if not session or session.get("token") != token:
                return None
            return {"state": session["state"], "error": session.get("error")}

    def release(self, token, holder):
        """This holder has finished. The session stops when nobody else
        holds it. Doesn't wait for it."""
        with self._lock:
            session = self._session
            if not session or session.get("token") != token \
                    or session.get("state") not in ("connecting", "streaming"):
                return
            session["holders"].discard(holder)
            if not session["holders"]:
                session["ending"] = True
                self.request_stop()

    def add_viewer(self, viewer, token):
        """Attach a viewer of the caller's own to that session. False
        when it is over. While the camera is still waking it gets
        everything from the first byte, which starts with a whole
        picture; the next one can be 4 seconds later."""
        with self._lock:
            info = self.session_info(token)
            if info is None or info["state"] not in ("connecting", "streaming"):
                return False
            viewer.token = token
            tables = (self._tables.packets()
                      if info["state"] == "streaming" else None)
            if tables:
                viewer.offer(tables)
            self._viewers.append(viewer)
            return True

    def _run(self, camera_id, token):
        try:
            blinkloop.run_sync(self._session_main(camera_id, token))
        except Exception as exc:  # noqa: BLE001 - the pane shows the message
            log.warning("live view session failed: %s", exc)
            with self._lock:
                if self._session and self._session.get("token") == token:
                    self._session["state"] = "error"
                    self._session["error"] = str(exc)[:200]
            self._end_session(token, "error")

    async def _session_main(self, camera_id, token):
        """The blink-loop side: the whole websocket session."""
        blink = blink_client.session.blink
        if blink is None:
            raise LiveViewError("not signed in to Blink")
        cam = None
        for c in blink.cameras.values():
            if str(c.camera_id) == camera_id:
                cam = c
                break
        if cam is None:
            raise LiveViewError(f"camera {camera_id} not on the account")

        # Open the session. A camera that does not answer, or whose
        # relay sends no first payload, within CONNECT_TIMEOUT_S ends
        # the session with a clear error the pane offers a retry for.
        try:
            stream = await asyncio.wait_for(
                cam.init_livestream(), timeout=CONNECT_TIMEOUT_S)
        except asyncio.TimeoutError:
            raise LiveViewError(
                "the camera did not answer in time. Press Restart "
                "to try again.") from None
        except Exception as exc:  # noqa: BLE001
            raise LiveViewError(f"could not open the stream: {exc}") from exc
        async with stream:
            with self._lock:
                if self._session and self._session.get("token") == token:
                    self._stream = stream
            # State stays "connecting" until the first payload really
            # arrives, so the pane knows the picture has not started.
            it = stream.iter_mpegts().__aiter__()
            try:
                first_payload = await asyncio.wait_for(
                    it.__anext__(), timeout=CONNECT_TIMEOUT_S)
            except asyncio.TimeoutError:
                raise LiveViewError(
                    "the camera did not open its stream in time. "
                    "Press Restart to try again.") from None
            except StopAsyncIteration:
                raise LiveViewError(
                    "the camera closed the stream straight away") from None
            if self.session_info(token) is None:
                return      # replaced while the camera was waking up
            self._last_payload = time.time()
            with self._lock:
                if self._session and self._session.get("token") == token:
                    self._session["state"] = "streaming"
            self._dispatch(first_payload)
            try:
                async for payload in it:
                    if self._stop.is_set() or self.session_info(token) is None:
                        break
                    self._last_payload = time.time()
                    self._dispatch(payload)
                    self._tick_recording()
                    self._check_stall()
            except Exception as exc:  # noqa: BLE001 - stream drop, not fatal
                if not self._stop.is_set():
                    log.info("live view stream ended: %s", exc)
            finally:
                with self._lock:
                    if self._stream is stream:
                        self._stream = None
        # The relay ended (Blink closes live views after a few minutes)
        # or the pane asked to stop.
        self._end_session(token, "stopped" if self._stop.is_set() else "ended")

    def _check_stall(self):
        if time.time() - self._last_payload > STALL_TIMEOUT_S:
            log.warning("live view stalled, stopping")
            with self._lock:
                if self._session:
                    self._session["state"] = "stalled"
            self.request_stop()

    def request_stop(self):
        """Ask the streaming coroutine to end (safe from any thread)."""
        self._stop.set()
        with self._lock:
            stream = self._stream
        if stream is not None:
            try:
                blinkloop.get_loop().call_soon_threadsafe(stream.stop)
            except RuntimeError:
                pass

    def _end_session(self, token, how):
        """Session over: end that session's viewer streams, save a
        recording, clear the session (kept for the status call,
        state = how). Only viewers of this token are touched: a new
        session may already be running with its own viewers."""
        with self._lock:
            viewers = [v for v in self._viewers
                       if getattr(v, "token", None) == token]
            for v in viewers:
                self._viewers.remove(v)
            session = self._session
            if session and session.get("token") == token and how != "error":
                session["state"] = how
            elif session and session.get("token") == token:
                pass  # error state already set by _run
            self._recording_stop(how)
        for v in viewers:
            v.close()

    # ---------------- fan-out ----------------

    def _dispatch(self, payload):
        """One TS payload: to the recording and to the viewers of the
        CURRENT session only. An old session's payloads must never
        reach the new camera's pane."""
        with self._lock:
            token = self._session.get("token") if self._session else None
            viewers = [v for v in self._viewers
                       if getattr(v, "token", None) == token]
            rec = self._recorder
            self._tables.feed(payload)
        for v in viewers:
            v.offer(payload)
        if rec is not None:
            try:
                rec.feed(payload)
            except RecordError as exc:
                log.warning("recording encoder died: %s", exc)
                self._recording_stop("encoder died")

    def subscribe_viewer(self, fmt="mjpeg"):
        """A new viewer connection. fmt is "mjpeg" (picture only, for
        an <img> tag) or "fmp4" (picture and sound, for an MSE
        <video> player). Raises LiveViewError when nothing is
        streaming."""
        with self._lock:
            session = self._session
            if not session or session.get("state") != "streaming":
                raise LiveViewError("no live view streaming")
            if fmt == "fmp4":
                viewer = Fmp4Viewer()
            elif fmt == "audio":
                viewer = AudioViewer()
                tables = self._tables.packets()
                if tables:
                    viewer.offer(tables)
            else:
                viewer = MjpegViewer()
            viewer.token = session.get("token")
            self._viewers.append(viewer)
        try:
            viewer.start()
        except Exception:
            # the encoder could not start: drop the viewer so a dead
            # one is never left in the list (it would never produce a
            # frame and the pane would hang until its timeout)
            with self._lock:
                if viewer in self._viewers:
                    self._viewers.remove(viewer)
            viewer.close()
            raise
        return viewer

    def unsubscribe_viewer(self, viewer):
        with self._lock:
            if viewer in self._viewers:
                self._viewers.remove(viewer)
        viewer.close()

    # ---------------- recording ----------------

    def record_start(self):
        with self._lock:
            session = self._session
            if not session or session.get("state") != "streaming":
                raise LiveViewError("start the live view first")
            if self._recorder is not None:
                raise LiveViewError("already recording")
            rec = Recorder(new_recording_id(), session.get("camera") or "")
            rec.start(self.store.clip_path(rec.clip_id))
            self._recorder = rec
            log.info("live recording %s started", rec.clip_id)
        return self.status()

    def record_continue(self):
        with self._lock:
            if self._recorder is None:
                raise LiveViewError("not recording")
            self._recorder.continue_recording()
        return self.status()

    def record_stop(self):
        with self._lock:
            return self._recording_stop("stopped")

    def _tick_recording(self):
        with self._lock:
            rec = self._recorder
            if rec is None:
                return
            state = rec.tick()
            if state == "expired":
                log.info("live recording %s: no continue, saving", rec.clip_id)
                self._recording_stop("confirm timeout")

    def _recording_stop(self, reason):
        """Stop the recorder (under the lock) and save what it wrote.
        Returns the saved clip info or None. Caller holds _lock or is
        _end_session (which holds it)."""
        rec = self._recorder
        self._recorder = None
        if rec is None:
            return None
        saved = rec.stop()
        if saved is None:
            log.warning("live recording %s produced no file (%s)",
                        rec.clip_id, reason)
            return None
        record = self.store.register_recording(
            saved["clip_id"], camera=rec.camera, timestamp=_now(),
            size=saved["size"], event="Live view", source="live")
        if saved.get("duration"):
            self.store.update(saved["clip_id"], duration=saved["duration"])
            record["duration"] = saved["duration"]
        log.info("live recording %s saved (%d bytes, %s, %ss)",
                 saved["clip_id"], saved["size"], reason,
                 saved.get("duration"))
        self._last_saved = {"clip_id": saved["clip_id"],
                            "size": saved["size"], "camera": rec.camera}
        self._process_saved(saved["clip_id"], record)
        return {"clip_id": saved["clip_id"], "size": saved["size"],
                "camera": rec.camera, "duration": saved.get("duration")}

    def _process_saved(self, clip_id, record):
        """Thumbnail, share variant and AI tagging for a saved live
        recording, off the request path."""
        def work():
            try:
                thumbnails.make_thumbnail(
                    self.store.clip_path(clip_id),
                    self.store.thumb_path(clip_id),
                    duration=record.get("duration"))
                rec = self.store.get(clip_id)
                if rec is not None:
                    self.store.update(clip_id, cached=True,
                                      thumbnail_cached=True)
            except Exception as exc:  # noqa: BLE001
                log.warning("live recording %s thumbnail failed: %s",
                            clip_id, exc)
            try:
                transcode.make_share_variant(
                    self.store.clip_path(clip_id),
                    self.store.share_path(clip_id))
            except transcode.ShareError as exc:
                log.warning("live recording %s share variant: %s",
                            clip_id, exc)
            except Exception as exc:  # noqa: BLE001
                log.warning("live recording %s share variant failed: %s",
                            clip_id, exc)
            self.store.clear_strays(clip_id)
            try:
                from ..ai import autotag
                autotag.schedule(self.store, self.store.get(clip_id) or record)
            except Exception as exc:  # noqa: BLE001
                log.warning("live recording %s tagging schedule failed: %s",
                            clip_id, exc)
        self._save_thread = threading.Thread(target=work, daemon=True,
                                             name="liveview-save")
        self._save_thread.start()

    # ---------------- stop / shutdown ----------------

    def stop(self):
        """Stop the session (saving a recording), wait for the thread.
        The join is outside the lock: the session thread needs the
        lock to end itself, and holding it across the join froze the
        whole blink loop (the stall on camera switch)."""
        self.request_stop()
        with self._lock:
            thread = self._thread
            token = self._session.get("token") if self._session else None
            self._thread = None
        if thread is not None and thread.is_alive() \
                and thread is not threading.current_thread():
            thread.join(timeout=10)
        with self._lock:
            self._recording_stop("stopped")
            viewers = [v for v in self._viewers
                       if token is None or getattr(v, "token", None) == token]
            for v in viewers:
                self._viewers.remove(v)
        for v in viewers:
            v.close()
        return self.status()

    def _stop_locked(self):
        self.request_stop()

    def shutdown(self):
        self.stop()