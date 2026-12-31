"""The blink loop: every blinkpy coroutine runs on ONE background loop.

Regression cover for the clips-not-streaming bug: blinkpy's aiohttp
session is bound to the loop it was created on, so calls from another
loop died with "Timeout context manager should be used inside a task"
and the clip manifest never refreshed.
"""

import asyncio
import unittest

from app import blinkloop


class BlinkloopTest(unittest.TestCase):
    def test_run_sync_and_run_async_share_one_loop(self):
        loops = []

        def record():
            async def _coro():
                loops.append(asyncio.get_running_loop())
                return "ok"
            return _coro()

        self.assertEqual(blinkloop.run_sync(record()), "ok")

        async def _main():
            return await blinkloop.run_async(record())

        self.assertEqual(asyncio.run(_main()), "ok")
        self.assertEqual(len(loops), 2)
        self.assertIs(loops[0], loops[1])
        self.assertIs(loops[0], blinkloop.get_loop())

    def test_run_async_timeout(self):
        async def _main():
            async def _slow():
                await asyncio.sleep(5)
            with self.assertRaises(asyncio.TimeoutError):
                await blinkloop.run_async(_slow(), timeout=0.05)
        asyncio.run(_main())

    def test_clips_loop_shim_is_the_same_module(self):
        from app.clips import loop as clips_loop
        self.assertIs(clips_loop.run_sync, blinkloop.run_sync)
        self.assertIs(clips_loop.submit, blinkloop.submit)
        self.assertIs(clips_loop.get_loop, blinkloop.get_loop)


if __name__ == "__main__":
    unittest.main()
