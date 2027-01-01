"""Exercise a live effects change with real Opus decoding but no speakers."""

from contextlib import closing
from math import ceil
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from imageio_ffmpeg import get_ffmpeg_exe
import numpy as np

from karaoke import playback
from karaoke.playback import AudioPlayer, BLOCK, FRAME, RATE


class Capture:
    def __init__(self):
        self.pcm = bytearray()
        self.started = None
        self.starved = False

    def elapsed_ms(self):
        return (time.perf_counter() - self.started) * 1000 if self.started else 0

    def pending(self):
        played = self.elapsed_ms() * RATE * FRAME / 1000
        return max(0, ceil((len(self.pcm) - played) / BLOCK))

    def write(self, data):
        if self.started is None:
            self.started = time.perf_counter()
        elif len(self.pcm) >= RATE * FRAME // 4 and not self.pending():
            self.starved = True
        self.pcm.extend(data)

    def close(self):
        pass


class ContinuousPlaybackTests(unittest.TestCase):
    def test_vocal_switch_uses_one_device_and_preserves_adjustments(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tracks = [root / "instrumental.opus", root / "original.opus"]
        for path, hz in zip(tracks, [320, 640]):
            subprocess.run([
                get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi",
                "-i", f"sine=f={hz}:r={RATE}:d=3", "-ac", "2", "-c:a", "libopus", str(path),
            ], check=True)
        device = Capture()
        output = self.enterContext(patch.object(playback, "_WaveOut", return_value=device))
        p = self.enterContext(closing(AudioPlayer(tracks[0], 3000, 0, original=tracks[1])))
        p.configure(1.2, 2, -1)
        p.set_vocal_level(0)
        p.play()
        deadline = time.perf_counter() + 10
        requests = [(400, True), (1700, False)]
        while not p.paused:
            self.assertLess(time.perf_counter(), deadline)
            if requests and p.position_ms >= requests[0][0]:
                _, enabled = requests.pop(0)
                p.set_vocals(enabled)
                self.assertEqual(p.vocals, enabled)
            time.sleep(.005)
        self.assertIsNone(p.error)
        output.assert_called_once()
        self.assertFalse(device.starved)
        pcm = np.frombuffer(device.pcm, dtype="<i2")[::2]
        self.assertAlmostEqual(len(pcm) / RATE, 2.5, delta=.01)
        for offset, hz in [(0.1, 320), (1.05, 640), (2.05, 320)]:
            window = pcm[round(offset * RATE):round((offset + .22) * RATE)]
            peak = np.argmax(abs(np.fft.rfft(window * np.hanning(len(window)))))
            self.assertAlmostEqual(peak * RATE / len(window), hz * 2 ** (2 / 12), delta=4)

    def test_change_effects_without_reset_or_silence(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "tone.opus"
        subprocess.run([
            get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi",
            "-i", f"sine=f=440:r={RATE}:d=3", "-ac", "2", "-c:a", "libopus", str(path),
        ], check=True)
        device = Capture()
        output = self.enterContext(patch.object(playback, "_WaveOut", return_value=device))
        player = self.enterContext(closing(AudioPlayer(path, 3000, 0)))
        player.play()
        deadline = time.perf_counter() + 10
        changed = False
        checkpoint = None
        while not player.paused:
            self.assertLess(time.perf_counter(), deadline)
            position = player.position_ms
            if not changed and position >= 300:
                player.configure(1.5, 4, -2)
                changed = True
            if position >= 2200 and checkpoint is None:
                checkpoint = (position, device.elapsed_ms())
            time.sleep(.005)

        self.assertIsNone(player.error)
        self.assertTrue(player.finished)
        self.assertEqual(player.position_ms, 3000)
        output.assert_called_once()
        self.assertFalse(device.starved)

        pcm = np.frombuffer(device.pcm, dtype="<i2")[::2]
        self.assertTrue(2 * RATE < len(pcm) < 2.6 * RATE)
        # Near the end the lyric clock must also run at the new speed.
        self.assertIsNotNone(checkpoint)
        position, elapsed = checkpoint
        self.assertAlmostEqual(len(pcm) * 1000 / RATE - elapsed, (3000 - position) / 1.5, delta=60)
        for window, hz in [(pcm[:RATE // 4], 440), (pcm[-RATE // 2:-RATE // 12], 440 * 2 ** (4 / 12))]:
            spectrum = abs(np.fft.rfft(window * np.hanning(len(window))))
            self.assertAlmostEqual(np.argmax(spectrum) * RATE / len(window), hz, delta=3)
        # Inspect 5 ms windows across the transition, excluding codec boundary padding.
        middle = pcm[RATE // 10:-RATE // 10]
        size = RATE // 200
        windows = middle[:len(middle) // size * size].reshape(-1, size)
        self.assertGreater(abs(windows).max(axis=1).min(), 100)

    def test_vocal_level_attenuates_live_without_reset_or_starvation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        backing, original = root / "instrumental.opus", root / "original.opus"
        t = np.arange(3 * RATE) / RATE
        bg = .25 * np.sin(2 * np.pi * 320 * t)
        voc = .25 * np.sin(2 * np.pi * 880 * t)
        for path, signal in ((backing, bg), (original, bg + voc)):
            subprocess.run([
                get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "f32le", "-ar", str(RATE),
                "-ac", "1", "-i", "pipe:0", "-ac", "2", "-c:a", "libopus", "-b:a", "192k", str(path),
            ], input=signal.astype("<f4").tobytes(), check=True)
        device = Capture()
        output = self.enterContext(patch.object(playback, "_WaveOut", return_value=device))
        p = self.enterContext(closing(AudioPlayer(backing, 3000, 0, original=original)))
        self.assertEqual(p.vocal_level, playback.VOCAL_LEVEL_DEFAULT)
        p.set_vocal_level(0)
        p.set_vocals(True)
        p.play()
        deadline = time.perf_counter() + 10
        attenuated = False
        while not p.paused:
            self.assertLess(time.perf_counter(), deadline)
            if not attenuated and p.position_ms >= 900:
                p.set_vocal_level(-4)
                self.assertEqual(p.vocal_level, -4)
                attenuated = True
            time.sleep(.005)
        self.assertIsNone(p.error)
        output.assert_called_once()
        self.assertFalse(device.starved)
        pcm = np.frombuffer(device.pcm, dtype="<i2")[::2]

        def band(offset_s):
            win = pcm[round(offset_s * RATE):round((offset_s + .5) * RATE)]
            spec = abs(np.fft.rfft(win * np.hanning(len(win))))
            return float(spec[160]), float(spec[440])

        bg0, voc0 = band(0.2)
        bg4, voc4 = band(2.0)
        self.assertAlmostEqual(bg4 / bg0, 1.0, delta=.08)
        self.assertAlmostEqual(voc4 / voc0, 10 ** (-10.0 / 20.0), delta=.06)
