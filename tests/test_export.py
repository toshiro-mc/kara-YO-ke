"""Verify standalone video export using only generated local media."""

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from imageio_ffmpeg import get_ffmpeg_exe
import numpy as np
from PIL import Image

from karaoke import package
from karaoke.audio import RATE, save_wav
from karaoke.instrumental import export_video
from karaoke.timeline import Project, Word


class VideoExportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.root / "Видео [1].mp4"

    def test_self_contained_kyo_restores_lead_in_lyrics_and_background(self):
        source = self.root / "Песня.kyo"
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            image = work / "red.jpg"
            Image.new("RGB", (192, 108), "red").save(image)
            wav = work / "audio.wav"
            samples = np.zeros((2, RATE))
            samples[:, RATE // 4] = .5
            save_wav(wav, samples)
            song = Project("Song", "Band", 1000, [Word("Test", 100, 800)], label_language="en")
            package.pack(song, wav, [image], source, work, lambda _: None)

        updates = []
        with patch("karaoke.render._photo", side_effect=AssertionError("Already prepared")):
            export_video(source, self.target, progress=updates.append)
        self.assertEqual(updates, sorted(updates))
        self.assertEqual((updates[0], updates[-1]), (0, 1))
        self.assertEqual(set(self.root.iterdir()), {source, self.target})
        decoder = [get_ffmpeg_exe(), "-v", "error", "-i", str(self.target)]
        raw = subprocess.check_output(decoder + ["-ac", "1", "-ar", "48000", "-f", "f32le", "-"])
        audio = np.frombuffer(raw, dtype="<f4")
        self.assertAlmostEqual(len(audio) / 48000, 9.9, delta=.04)
        self.assertAlmostEqual(np.argmax(abs(audio)) / 48000, 9.15, delta=.01)
        raw = subprocess.check_output(decoder + [
            "-ss", "9.6", "-frames:v", "1", "-vf", "scale=320:180",
            "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
        ])
        frame = np.frombuffer(raw, dtype=np.uint8).reshape((180, 320, 3))
        self.assertGreater(frame[10, 10, 0], 95)
        red, green, blue = frame[40:65, 110:210].transpose(2, 0, 1)
        self.assertGreater(np.count_nonzero((red > 200) & (green > 110) & (blue < 110)), 20)

    def test_copy_does_not_transcode_or_replace_source(self):
        source = self.root / "Original.MP4"
        source.write_bytes(b"original")
        with self.assertRaises(ValueError):
            export_video(source, source, overwrite=True)
        self.target.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            export_video(source, self.target)
        self.assertEqual(self.target.read_bytes(), b"existing")
        export_video(source, self.target, overwrite=True)
        self.assertEqual(self.target.read_bytes(), b"original")
        self.assertEqual(source.read_bytes(), b"original")

    def test_cancel_or_invalid_package_preserves_destination_and_cleans_up(self):
        source = self.root / "Original.mp4"
        source.write_bytes(b"x" * (2 * 1024 * 1024))
        self.target.write_bytes(b"existing")

        def cancel(value):
            if value > 0:
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            export_video(source, self.target, overwrite=True, progress=cancel)
        invalid = self.root / "broken.kyo"
        invalid.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            export_video(invalid, self.target, overwrite=True)
        self.assertEqual(self.target.read_bytes(), b"existing")
        self.assertEqual(set(self.root.iterdir()), {source, self.target, invalid})
