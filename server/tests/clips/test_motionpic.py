"""Choosing a clip's picture from its movement. Makes small clips with
ffmpeg, so it is skipped where ffmpeg is missing."""

import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from app.clips import motionpic, settings_store, thumbnails

SCENE = "testsrc2=s=320x180:r=10:d=10,eq=saturation=0,trim=end_frame=1,loop=99:1:0,setpts=N/10/TB"


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not available")
class MotionPictureTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.clip = os.path.join(self._tmp.name, "11.mp4")

    def make(self, extra=""):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        SCENE + extra, "-pix_fmt", "yuv420p", "-y", self.clip],
                       check=True)

    def test_picks_the_seconds_when_something_is_there(self):
        self.make(",drawbox=x=100:y=60:w=80:h=70:color=white:t=fill:"
                  "enable='between(t,6,7.4)'")
        t = motionpic.best_time(self.clip, 10.0)
        self.assertIsNotNone(t)
        self.assertTrue(6.0 <= t <= 7.4, t)

    def test_never_a_black_picture(self):
        self.make(",drawbox=x=0:y=0:w=320:h=180:color=black:t=fill:"
                  "enable='between(t,4,6.9)'")
        t = motionpic.best_time(self.clip, 10.0)
        self.assertFalse(t is not None and 4.0 <= t <= 6.9, t)

    def test_nothing_moves_or_unreadable_gives_none(self):
        self.make()
        self.assertIsNone(motionpic.best_time(self.clip, 10.0))
        with open(self.clip, "wb") as f:
            f.write(b"not a video")
        self.assertIsNone(motionpic.best_time(self.clip, 10.0))


class ChoiceTests(unittest.TestCase):
    def offset(self, movement, best):
        with mock.patch.object(settings_store, "by_movement", return_value=movement), \
             mock.patch.object(settings_store, "thumbnail_offset", return_value=3.0), \
             mock.patch.object(motionpic, "best_time", **best):
            return thumbnails.choose_offset("11.mp4", 20.0)

    def test_set_time_is_used_when_chosen_or_when_nothing_is_found(self):
        self.assertEqual(self.offset(True, {"return_value": 8.5}), 8.5)
        self.assertEqual(self.offset(False, {"return_value": 8.5}), 3.0)
        self.assertEqual(self.offset(True, {"return_value": None}), 3.0)
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.offset(True, {"side_effect": OSError("x")}), 3.0)


if __name__ == "__main__":
    unittest.main()
