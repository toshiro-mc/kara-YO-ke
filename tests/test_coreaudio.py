"""Exercise the Audio Queue contract on both platforms. Device tests are opt-in."""

from contextlib import closing
import ctypes as c
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from karaoke import coreaudio, playback
from karaoke.playback import BLOCK, FRAME, RATE, QUEUE_BLOCKS


class FakeAudioToolbox:
    """Return buffers independently of the sample clock, as Core Audio does."""

    sample = None
    starts = stops = disposals = 0

    def __init__(self):
        self.memory = []
        self.buffers = []

    def AudioQueueNewOutput(self, fmt, callback, user, loop, mode, flags, handle):
        self.callback = callback
        c.cast(handle, c.POINTER(c.c_void_p))[0] = 123
        return 0

    def AudioQueueAllocateBuffer(self, queue, size, out):
        data = c.create_string_buffer(size)
        buf = coreaudio._Buffer(size, c.addressof(data), 0)
        self.memory.append((data, buf))
        c.cast(out, c.POINTER(coreaudio._BufferRef))[0] = c.pointer(buf)
        return 0

    def AudioQueueEnqueueBuffer(self, queue, buf, count, packets):
        self.buffers.append(buf)
        return 0

    def AudioQueueStart(self, queue, start):
        self.starts += 1
        return 0

    def AudioQueueGetCurrentTime(self, queue, timeline, out, discontinuity):
        if self.sample is None:
            return coreaudio._INVALID_RUN_STATE
        stamp = c.cast(out, c.POINTER(coreaudio._TimeStamp)).contents
        stamp.flags = 1
        stamp.sample = self.sample
        return 0

    def AudioQueueStop(self, queue, immediate):
        self.stops += 1
        self.sample = 0
        return 0

    def AudioQueueDispose(self, queue, immediate):
        self.disposals += 1
        return 0


class AudioQueueTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeAudioToolbox()
        self.enterContext(patch.object(coreaudio, "_audio_toolbox", return_value=self.api))

    def test_device_selection(self):
        with patch.object(sys, "platform", "win32"), patch.object(playback, "_WinMM") as win:
            self.assertIs(playback._WaveOut(), win.return_value)
        with patch.object(sys, "platform", "darwin"), closing(playback._WaveOut()) as mac:
            self.assertIsInstance(mac, coreaudio.AudioQueue)
            self.assertEqual(len(self.api.memory), QUEUE_BLOCKS)

    def test_callback_returns_memory_before_the_last_sample_is_played(self):
        device = self.enterContext(closing(coreaudio.AudioQueue(RATE, BLOCK, 2)))
        self.assertEqual(device.elapsed_ms(), 0)
        data = b"\x00\x01\x02\x03" * (BLOCK // FRAME)
        device.write(data)
        device.write(bytes(FRAME))
        self.assertEqual(self.api.starts, 1)
        self.assertEqual(device.pending(), 2)
        first, last = self.api.buffers
        self.assertEqual(c.string_at(first.contents.data, first.contents.size), data)
        self.assertEqual(last.contents.size, FRAME)
        self.assertEqual(device.elapsed_ms(), 0)
        self.api.sample = -400
        self.assertEqual(device.elapsed_ms(), 0)
        self.api.callback(None, 123, first)
        self.api.callback(None, 123, last)
        self.api.sample = 480
        self.assertEqual(device.elapsed_ms(), 10)
        self.assertEqual(device.pending(), 1)
        self.api.sample = 5000
        elapsed = (BLOCK // FRAME + 1) * 1000 / RATE
        self.assertEqual(device.elapsed_ms(), elapsed)
        self.assertEqual(device.pending(), 0)
        device.write(bytes(BLOCK))
        self.assertEqual((self.api.stops, self.api.starts), (1, 2))
        self.assertEqual(device.elapsed_ms(), elapsed)
        self.api.sample = 240
        self.assertAlmostEqual(device.elapsed_ms(), elapsed + 5)

    def test_device_failure_and_interrupted_playback_release_resources(self):
        with patch.object(self.api, "AudioQueueAllocateBuffer", return_value=-66680):
            with self.assertRaises(coreaudio.AudioQueueError):
                coreaudio.AudioQueue(RATE, BLOCK, 1)
        self.assertEqual(self.api.disposals, 1)
        with closing(coreaudio.AudioQueue(RATE, BLOCK, 1)) as device:
            device.write(bytes(BLOCK))
            with patch.object(coreaudio.time, "monotonic", return_value=time.monotonic() + 10):
                with self.assertRaises(coreaudio.AudioQueueError):
                    device.elapsed_ms()
        device.close()
        self.assertEqual(self.api.disposals, 2)


if sys.platform == "darwin" and os.getenv("KARAOKE_TEST_AUDIO") == "1":
    class MacOutputTests(unittest.TestCase):
        def test_silent_opus_pause_seek_change_effects_and_finish(self):
            path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "silence.opus"
            subprocess.run([playback.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi",
                            "-i", f"anullsrc=r={RATE}:cl=stereo:d=2", "-c:a", "libopus", str(path)], check=True)
            player = self.enterContext(closing(playback.AudioPlayer(path, 2000, 100, original=path)))

            def wait_until(condition):
                deadline = time.monotonic() + 5
                while not condition():
                    self.assertIsNone(player.error)
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.005)

            player.play()
            wait_until(lambda: player.position_ms >= 250)
            player.pause()
            frozen = player.position_ms
            self.assertLess(frozen, 500)
            time.sleep(.08)
            self.assertEqual(player.position_ms, frozen)
            player.seek(750)
            player.play()
            wait_until(lambda: player.position_ms >= 900)
            player.configure(1.25, 3)
            player.set_vocal_level(50)
            wait_until(lambda: player.position_ms >= 1300)
            player.seek(1700)
            wait_until(lambda: player.finished)
            self.assertIsNone(player.error)
            self.assertEqual(player.position_ms, 2100)
