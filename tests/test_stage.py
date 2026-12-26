"""Read back live Qt frames without opening a window or an audio device."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from PySide6.QtGui import QFontDatabase, QImage
from PySide6.QtWidgets import QApplication

from karaoke.render import FADE_MS
from karaoke.stage import Stage
from karaoke.subtitles import ROW_Y
from karaoke.timeline import Project, Word


class StageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = QApplication.instance() or QApplication([])
        # Windows' offscreen plugin does not enumerate the desktop fonts.
        if os.name == "nt":
            font = Path(os.environ["WINDIR"]) / "Fonts/segoeuib.ttf"
            index = QFontDatabase.addApplicationFont(str(font))
            if index >= 0:
                cls.addClassCleanup(QFontDatabase.removeApplicationFont, index)

    def stage(self, words, images=None):
        stage = Stage(Project("Song", "Band", 60_000, words, label_language="en"), images or [])
        stage.resize(960, 540)
        self.addCleanup(stage.close)
        return stage

    @staticmethod
    def frame(stage, ms):
        stage.set_position(ms)
        return stage.grab().toImage()

    def test_subpixel_fill_at_sixty_hz_even_on_a_sustained_narrow_letter(self):
        stage = self.stage([Word("I", 0, 6400)])
        previous = None
        for n in range(60):
            frame = self.frame(stage, 12_000 + n * 1000 / 60)
            word = frame.copy(455, 127, 50, 60)
            self.assertNotEqual(word, previous, f"Fill stalled on frame {n}")
            previous = word

    def test_pause_between_words_and_reverse_seek(self):
        stage = self.stage([Word("Hello", 0, 700), Word("World", 1200, 3200)])
        self.assertEqual(len(stage.sections[0].lines), 1)

        def row(ms):
            return self.frame(stage, ms).copy(0, 120, 960, 70)

        held = row(9700)
        self.assertEqual(held, row(10_199.9))
        self.assertNotEqual(held, row(11_500))
        self.assertEqual(held, row(9900))
        self.assertNotEqual(held, row(9450))

    def test_fixed_rows_preview_and_active_pair_switch(self):
        stage = self.stage([Word("Test", i * 1000, i * 1000 + 800, True) for i in range(6)])

        def colours(ms):
            image = self.frame(stage, ms).convertToFormat(QImage.Format.Format_RGBA8888)
            pixels = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(540, 960, 4)
            names = {"A": (255, 172, 20), "W": (255, 255, 255), "P": (205, 213, 223)}
            result = []
            for y in ROW_Y:
                region = pixels[y // 2 - 25:y // 2 + 25, 400:560, :3]
                result.append("".join(k for k, colour in names.items()
                                      if (region == colour).all(axis=2).any()))
            return result

        self.assertEqual(colours(8800), ["W", "W", "P", "P"])
        self.assertEqual(colours(9500), ["AW", "W", "P", "P"])
        self.assertEqual(colours(10_900), ["A", "A", "P", "P"])
        self.assertEqual(colours(11_500), ["P", "P", "AW", "W"])
        self.assertEqual(colours(13_500), ["AW", "W", "", ""])
        self.assertEqual(colours(9500), ["AW", "W", "P", "P"])

    def test_intro_break_preview_and_outro(self):
        stage = self.stage([Word("First", 14_000, 16_000), Word("Next", 34_000, 36_000)])
        self.assertEqual([(s.start_ms, s.count_ms, s.finish_ms) for s in stage.sections],
                         [(5000, 10_000, 16_000), (16_000, 30_000, 38_000)])
        background = self.frame(stage, 45_000)
        # Compare the ring and detect the bar above its own black panel.
        for time, countdown, bar in [(2000, False, False), (8000, False, True),
                                    (10_000, True, False), (14_000, False, False),
                                    (16_000, False, True), (30_000, True, False),
                                    (38_000, False, False)]:
            with self.subTest(time=time):
                frame = self.frame(stage, time)
                ring = (440, 32, 80, 80)
                self.assertEqual(frame.copy(*ring) != background.copy(*ring), countdown)
                contrast = frame.pixelColor(278, 309).green() - frame.pixelColor(278, 301).green()
                self.assertEqual(contrast > 50, bar)

    def test_panels_over_white_are_translucent_and_follow_scenes(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "white.jpg"
            Image.new("RGB", (192, 108), "white").save(path)
            stage = self.stage([Word("Here", 12_000, 13_000)], [path])
            # Title, timer, countdown circle and singing, sampled away from glyphs.
            for time, x, y in [(2000, 330, 260), (6000, 240, 260),
                               (9000, 460, 60), (12_000, 75, 260)]:
                frame = self.frame(stage, time)
                self.assertAlmostEqual(frame.pixelColor(x, y).red(), 127, delta=2)
                self.assertEqual(frame.pixelColor(0, y).red(), 255)
                self.assertEqual(self.frame(stage, 16_000).pixelColor(x, y).red(), 255)

    def test_crossfade_fit_and_edge_to_edge_framed_track(self):
        with tempfile.TemporaryDirectory() as root:
            images = [Path(root) / name for name in ("red.jpg", "blue.jpg")]
            for photo in images:
                Image.new("RGB", (192, 108), photo.stem).save(photo)
            stage = self.stage([Word("Here", 12_000, 13_000)], images)
            stage.resize(700, 500)
            first = self.frame(stage, 0)
            blend = self.frame(stage, 30_000 - FADE_MS / 2)
            second = self.frame(stage, 30_000)
            self.assertGreater(first.pixelColor(0, 0).red(), 245)
            self.assertAlmostEqual(blend.pixelColor(0, 0).red(), 127, delta=3)
            self.assertAlmostEqual(blend.pixelColor(0, 0).blue(), 127, delta=3)
            self.assertGreater(second.pixelColor(0, 0).blue(), 245)
            self.assertEqual(second.pixelColor(0, 498).name(), "#080f1d")
            self.assertEqual(second.pixelColor(120, 498).name(), "#68c6b3")
            self.assertEqual(second.pixelColor(580, 498).name(), "#48556b")
            self.assertEqual(self.frame(stage, stage.total_ms).pixelColor(698, 498).name(), "#68c6b3")
            self.assertEqual(first, self.frame(stage, 0))

    def test_player_keeps_both_edges_of_a_slide_on_a_square_screen(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "edges.jpg"
            image = Image.new("RGB", (192, 108), "black")
            image.paste("red", (0, 0, 12, 108))
            image.paste("blue", (180, 0, 192, 108))
            image.save(path)
            stage = self.stage([Word("Song", 11_000, 12_000)], [path])
            stage.resize(600, 600)
            frame = self.frame(stage, 20_000)
            self.assertGreater(frame.pixelColor(6, 300).red(), 245)
            self.assertGreater(frame.pixelColor(594, 300).blue(), 245)
