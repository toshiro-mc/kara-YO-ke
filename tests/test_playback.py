"""Use real Opus and FFmpeg filters, never open a speaker in the test suite."""

from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from imageio_ffmpeg import get_ffmpeg_exe
import numpy as np

from karaoke import playback
from karaoke.playback import AudioPlayer, RATE, _command


def encode(path, samples):
    subprocess.run([
        get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "f32le", "-ar", str(RATE),
        "-ac", "1", "-i", "pipe:0", "-ac", "2", "-c:a", "libopus", "-b:a", "192k", str(path),
    ], input=samples.astype("<f4").tobytes(), check=True)


class EffectsTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Тест.opus"
        self.time = np.arange(2 * RATE) / RATE

    def decode(self, start, speed, pitch, tone):
        pcm = subprocess.check_output(_command(self.path, 2300, 300, start, speed, pitch, tone))
        return np.frombuffer(pcm, dtype="<i2")[::2]

    def test_windows_uses_rubber_band_for_both_audio_and_lead_in(self):
        with patch.object(playback, "sys", platform="win32"):
            cmd = _command(self.path, 2300, 300, 50, .5, 6, 0)
        filters = cmd[cmd.index("-af") + 1]
        self.assertIn("adelay=12000S:all=1,apad=pad_dur=0.25,rubberband=tempo=0.5:pitch=", filters)
        self.assertNotIn("atempo=", filters)

    def test_mac_tempo_extremes_keep_late_audio_landmark_on_song_clock(self):
        # Both combinations need two atempo stages. A louder section near
        # the end checks timing independently of the final trim.
        samples = np.tile(.05 * np.sin(2 * np.pi * 440 * self.time), 12)
        samples[23 * RATE:23 * RATE + RATE // 5] *= 8
        encode(self.path, samples)
        start = 3456.789
        for speed, pitch in ((.5, 6), (1.5, -6)):
            with self.subTest(speed=speed, pitch=pitch), patch.object(playback, "sys", platform="darwin"):
                cmd = _command(self.path, 33000, 9000, start, speed, pitch, 0)
                self.assertNotIn("rubberband", cmd[cmd.index("-af") + 1])
                pcm = np.frombuffer(subprocess.check_output(cmd), dtype="<i2")[::2]
                self.assertEqual(len(pcm), round((33000 - start) * RATE / 1000 / speed))
                landmark = np.argmax(abs(pcm) > 4000) * speed / RATE + start / 1000
                self.assertAlmostEqual(landmark, 9 + 23, delta=.035)

    def test_seek_in_lead_in_and_independent_pitch_and_tempo(self):
        encode(self.path, .2 * np.sin(2 * np.pi * 440 * self.time))
        for speed, pitch in ((.5, 6), (1.5, -6), (.8, 0), (1, 0)):
            with self.subTest(speed=speed, pitch=pitch):
                samples = self.decode(50, speed, pitch, 0)
                self.assertEqual(len(samples), round(2.25 * RATE / speed))
                onset = np.argmax(abs(samples) > 500) * speed / RATE
                self.assertAlmostEqual(onset, .25, delta=.03)
                middle = samples[round(RATE * .5 / speed):round(RATE * 2 / speed)]
                spectrum = abs(np.fft.rfft(middle * np.hanning(len(middle))))
                hz = np.argmax(spectrum) * RATE / len(middle)
                self.assertAlmostEqual(hz, 440 * 2 ** (pitch / 12), delta=2)

    def test_seek_past_lead_in_with_audio_landmark(self):
        samples = np.zeros_like(self.time)
        samples[RATE:RATE + 480] = np.random.default_rng(42).uniform(-.3, .3, 480)
        encode(self.path, samples)
        for speed, pitch in ((1, 0), (1.5, 3), (.5, -2)):
            pcm = self.decode(900, speed, pitch, 3)
            self.assertEqual(len(pcm), round(1.4 * RATE / speed))
            self.assertAlmostEqual(np.argmax(abs(pcm)) * speed / RATE, .4, delta=.035)

    def test_tone_tilts_bass_and_treble(self):
        encode(self.path, sum(.2 * np.sin(2 * np.pi * f * self.time) for f in (80, 8000)))
        for tone in (-5, 5):
            spectrum = abs(np.fft.rfft(self.decode(300, 1, 0, tone)))
            ratio = spectrum[16000] / spectrum[160]
            if tone > 0:
                self.assertGreater(ratio, 2)
            else:
                self.assertLess(ratio, .5)


class Device:
    """Keep FFmpeg blocked on a full queue until the test moves the device clock."""

    ms = 0
    written = 0
    limit = playback.QUEUE_BLOCKS
    closed = drain = False

    @property
    def ready(self):
        return self.written >= self.limit

    def write(self, data):
        self.written += 1

    def pending(self):
        return 10 if self.ready and not self.drain else 0

    def elapsed_ms(self):
        return self.ms

    def close(self):
        self.closed = True


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "recording.opus"
        self.devices = []

        def open_device():
            device = Device()
            self.devices.append(device)
            return device

        self.enterContext(patch.object(playback, "_WaveOut", side_effect=open_device))
        self.player = AudioPlayer(self.path, 2000, 500)
        self.addCleanup(self.player.close)

    def wait(self, condition):
        deadline = time.perf_counter() + 5
        while not condition():
            self.assertLess(time.perf_counter(), deadline, self.player.error)
            time.sleep(.005)

    def test_follow_device_across_pause_reconfigure_seek_and_eof(self):
        encode(self.path, np.zeros(2 * RATE))
        decoders = []
        decoder = playback._Decoder

        def capture(*args):
            instance = decoder(*args)
            decoders.append(instance)
            return instance

        self.enterContext(patch.object(playback, "_Decoder", side_effect=capture))
        p = self.player
        p.play()
        self.wait(lambda: self.devices and self.devices[0].ready)
        device = self.devices[0]
        self.assertEqual(p.position_ms, 0)
        p.configure(1.5, -3, 0)
        self.wait(lambda: len(decoders) == 2 and len(decoders[1]._data) >= 12 * playback.BLOCK)
        self.assertEqual(len(self.devices), 1)
        # The next block contains the transition. Until the device reaches
        # that block, the first 140 ms must still use the old speed.
        boundary = device.written * 20
        device.limit += 1
        self.wait(lambda: device.ready)
        device.ms = 80
        self.wait(lambda: p.position_ms >= 80)
        self.assertAlmostEqual(p.position_ms, 80, delta=17)
        device.ms = boundary + 200
        self.wait(lambda: p.position_ms >= boundary + 300)
        p.pause()
        frozen = p.position_ms
        self.assertAlmostEqual(frozen, boundary + 300, delta=26)
        self.assertTrue(p.paused)
        self.wait(lambda: device.closed)
        self.assertEqual(p.position_ms, frozen)
        p.seek(1250)
        self.assertEqual(p.position_ms, 1250)
        p.play()
        self.wait(lambda: len(self.devices) == 2 and self.devices[1].ready)
        p.seek(2300)
        self.wait(lambda: len(self.devices) == 3 and self.devices[2].ready)
        self.devices[2].drain = True
        self.wait(lambda: p.finished)
        self.assertIsNone(p.error)
        self.assertEqual(p.position_ms, 2500)

    def test_close_cancels_pending_restarts_and_releases_file(self):
        encode(self.path, np.zeros(2 * RATE))
        p = self.player
        p.play()
        self.wait(lambda: self.devices and self.devices[0].ready)
        for i in range(20):
            p.seek(i * 20)
            p.configure(1 + .05 * (i % 5), i % 6, 2)
        p.close()
        p.close()
        self.path.unlink()
        self.assertTrue(all(device.closed for device in self.devices))
        self.assertTrue(p.paused)
        self.assertIsNone(p._thread)

    def test_bad_audio_fails_and_releases_device(self):
        self.path.write_bytes(b"not an ogg stream")
        self.player.play()
        self.wait(lambda: self.player.paused)
        self.player.close()
        self.assertTrue(self.player.error)
        self.assertFalse(self.player.finished)
        self.assertTrue(self.devices[0].closed)
