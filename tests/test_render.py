import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np
from PIL import Image
from imageio_ffmpeg import get_ffmpeg_exe

from karaoke.render import render
from karaoke.subtitles import lyric_lines, make_ass
from karaoke.timeline import Project, Word


class SubtitlesTest(unittest.TestCase):
    def test_silence_only_fills_missing_part_of_countdown(self):
        for offset in (0, 689, 4000, 7300):
            with self.subTest(offset=offset):
                project = Project("Заголовок", "Группа", 10_000, [Word("Текст", offset, 8000)])
                subtitles = make_ass(project)
                self.assertEqual("Заголовок" in subtitles, offset == 7300)
                self.assertEqual("ГРУППА" in subtitles, offset == 7300)
                countdown = [line for line in subtitles.splitlines() if r"\fs108" in line]
                self.assertEqual([x[-1] for x in countdown], list("4321"))
                for i, line in enumerate(countdown):
                    start = i + max(0, offset - 4000) / 1000
                    self.assertIn(f",0:00:{start:05.2f},0:00:{start + 1:05.2f},", line)

    def test_pause_between_words_is_not_sung(self):
        project = Project("Название", "", 15_000, [
            Word("Раз", 320, 657), Word("два", 858, 1128),
        ])
        ass = make_ass(project)
        cue, = (line for line in ass.splitlines() if r"\kf" in line)
        self.assertIn(",0:00:04.00,", cue)
        self.assertIn(r"{\kf34}Раз{\k20} {\kf27}два", cue)

    def test_line_breaks_and_long_words(self):
        words = [
            Word("Раз", 5, 210, line_end=True),
            Word("два", 214, 398),
            Word("три", 1800, 2056),
            Word("длинное" * 10, 2056, 3197),
        ]
        self.assertEqual(lyric_lines(words), [[word] for word in words])

    def test_sustained_last_note_keeps_phrase_together(self):
        phrase = [Word("И", 0, 250), Word("только", 250, 800),
                  Word("ты", 800, 9000, line_end=True)]
        self.assertEqual(lyric_lines(phrase), [phrase])

    def test_input_cannot_insert_ass_commands(self):
        project = Project("{\\fs1}\nПесня", "", 10_000, [Word(r"Слово\N", 7000, 9000)])
        ass = make_ass(project)
        self.assertNotIn(r"{\fs1}", ass)
        self.assertNotIn(r"Слово\N", ass)


class RenderTest(unittest.TestCase):
    def test_cancel_during_encoding_releases_the_files(self):
        class Cancelled(Exception):
            pass

        def cancel(value):
            if value > 0.06:
                raise Cancelled

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wav = root / "instrumental.wav"
            with wave.open(str(wav), "wb") as target:
                target.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                target.writeframes(bytes(44100 * 4))
            project = Project("Тест", "", 1000, [Word("Старт", 0, 900)])
            with self.assertRaises(Cancelled):
                render(project, wav, [], root / "out.mp4", root, cancel)

    def test_mp4_with_padded_audio_and_two_backgrounds(self):
        with tempfile.TemporaryDirectory(prefix="видео [тест] ") as directory:
            root = Path(directory)
            images = [root / "Красный фон.png", root / "Синий фон.jpg"]
            Image.new("RGB", (33, 99), "red").save(images[0])
            Image.new("RGB", (72, 39), "blue").save(images[1])
            wav = root / "минус.wav"
            with wave.open(str(wav), "wb") as target:
                target.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                noise = np.random.default_rng(42).integers(-8000, 8000, 44100 * 5, dtype="<i2")
                target.writeframes(noise.tobytes())
            output = root / "готово.mp4"
            project = Project("Тест", "", 2500, [Word("Старт", 500, 1980)])
            progress = []
            render(project, wav, images, output, root, progress.append)
            self.assertEqual(progress, sorted(progress))
            self.assertEqual(progress[-1], 1)

            decoder = [get_ffmpeg_exe(), "-v", "error", "-i", str(output)]
            sound = subprocess.check_output(decoder + ["-ac", "1", "-f", "f32le", "-"])
            samples = np.frombuffer(sound, dtype="<f4")
            self.assertAlmostEqual(len(samples) / 44100, 6, delta=0.03)
            self.assertLess(samples[:int(3.45 * 44100)].std(), 0.001)
            self.assertGreater(samples[int(3.55 * 44100):].std(), 0.02)

            video = subprocess.check_output(decoder + [
                "-vf", "fps=10,scale=320:180", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
            ])
            frames = np.frombuffer(video, dtype=np.uint8).reshape((-1, 180, 320, 3))
            self.assertEqual(len(frames), 60)
            red, blend, blue = frames[[8, 25, 45], 10, 10, :]
            self.assertGreater(red[0], 100)
            self.assertGreater(blue[2], 100)
            self.assertTrue(blend[0] > 45 and blend[2] > 45)

            # The first word is white until t=4.0, then fills with amber.
            def active_pixels(frame):
                r, g, b = frames[frame, 40:64, 95:225].transpose(2, 0, 1)
                return np.count_nonzero((r > 200) & (g > 115) & (g < 205) & (b < 100))

            white = np.all(frames[38, 40:64, 95:225] > 210, axis=2)
            self.assertGreater(np.count_nonzero(white), 30)
            self.assertEqual(active_pixels(38), 0)
            self.assertGreater(active_pixels(45), 0)
            self.assertGreater(active_pixels(54), active_pixels(45))
