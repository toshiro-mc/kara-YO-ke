"""Check what the singer sees at each transition in the ASS track."""

import re
import unittest

from karaoke.subtitles import make_ass
from karaoke.timeline import Project, Word


def centiseconds(clock):
    hours, minutes, seconds, cs = map(int, re.split("[:.]", clock))
    return ((hours * 60 + minutes) * 60 + seconds) * 100 + cs


class FixedRowsTest(unittest.TestCase):
    def setUp(self):
        labels = [f"Строка{i}" for i in range(1, 10)]
        words = [Word(label, 7000 + i * 1000, 7800 + i * 1000, line_end=True)
                 for i, label in enumerate(labels)]
        ass = make_ass(Project("Тест", "", 16_500, words))
        self.cues = []
        for line in ass.splitlines():
            if line.startswith("Style: Main,"):
                base_size = float(line.split(",")[2])
            if not line.startswith("Dialogue:"):
                continue
            _, begin, end, *_, body = line.split(",", 9)
            label = re.sub(r"\{[^}]*\}", "", body)
            if label not in labels:
                continue
            self.assertNotIn(r"\move", body)
            pos = re.search(r"\\pos\(([\d.]+),([\d.]+)\)", body)
            self.assertIsNotNone(pos)
            xy = tuple(map(float, pos.groups()))
            scale = {"fs": base_size, "fscx": 100, "fscy": 100}
            for tag, value in re.findall(r"\\(fs|fscx|fscy)([\d.]+)", body):
                scale[tag] = float(value)
            number = labels.index(label) + 1
            self.cues.append((centiseconds(begin), centiseconds(end), number, xy, scale, body))

    def test_only_the_finished_pair_is_replaced(self):
        slots = sorted({xy for _, _, _, xy, _, _ in self.cues}, key=lambda xy: xy[1])
        self.assertEqual(len({y for x, y in slots}), 4)
        self.assertEqual(len(slots), 4)
        # A zero denotes a vacant slot at the end of the song.
        screens = ["1234", "1234", "5634", "5634", "5678", "5678", "9078", "9078", "9000"]
        for index, expected in enumerate(screens):
            with self.subTest(singing=index + 1):
                now = 930 + index * 100
                screen = ["0"] * 4
                for start, stop, number, xy, _, _ in self.cues:
                    if start <= now < stop:
                        slot = slots.index(xy)
                        self.assertEqual(screen[slot], "0", "Overlapping lyrics")
                        screen[slot] = str(number)
                self.assertEqual("".join(screen), expected)

    def test_preview_and_highlight_have_identical_geometry(self):
        for number in range(1, 10):
            with self.subTest(line=number):
                events = [cue for cue in self.cues if cue[2] == number]
                start = 900 + (number - 1) * 100
                self.assertTrue(any(begin <= start - 30 < end for begin, end, *_ in events))
                self.assertTrue(any(begin == start and r"\kf80" in body
                                    for begin, _, _, _, _, body in events))
                for _, _, _, xy, size, _ in events:
                    self.assertEqual(xy, events[0][3])
                    self.assertEqual(size, self.cues[0][4])


class InterludeTest(unittest.TestCase):
    def test_strict_threshold_and_no_outro_countdown(self):
        for gap in (14_999, 15_000, 15_001):
            with self.subTest(gap=gap):
                song = Project("Song", "", 80_000, [
                    Word("Before", 0, 1000), Word("After", 1000 + gap, 19_000),
                ])
                ass = make_ass(song)
                expected = int(gap > 15_000)
                self.assertEqual(ass.count(r"\fs108"), 4 * (1 + expected))
                self.assertEqual(ass.count(r"\t(\clip"), expected)

    def test_repeated_breaks_restart_preview_and_countdown(self):
        # Nine seconds of padding. The first section has just one line.
        song = Project("Song", "", 110_000, [
            Word("Before", 0, 1000),
            Word("One", 21_000, 22_000, True), Word("Two", 22_000, 23_000, True),
            Word("Three", 23_000, 24_000, True), Word("Four", 24_000, 25_000, True),
            Word("Next", 86_300, 90_000),
        ], label_language="ru")
        cues = []
        for line in make_ass(song).splitlines():
            if line.startswith("Dialogue:"):
                _, start, end, *_, body = line.split(",", 9)
                if r"\p1" not in body:
                    cues.append((centiseconds(start), centiseconds(end),
                                 re.sub(r"\{[^}]*\}", "", body), body))

        def screen(now):
            return [label for start, end, label, _ in cues if start <= now < end]

        self.assertEqual(screen(925), ["Before"])
        self.assertCountEqual(screen(1000), ["Проигрыш", "00:20"])
        self.assertCountEqual(screen(2599), ["Проигрыш", "00:05"])
        for i in range(4):
            self.assertCountEqual(screen(2600 + 100 * i), [str(4 - i), "One", "Two", "Three", "Four"])
        self.assertCountEqual(screen(3000), ["One", "Two", "Three", "Four"])
        self.assertCountEqual(screen(3400), ["Проигрыш", "01:02"])
        self.assertCountEqual(screen(3430), ["Проигрыш", "01:01"])
        self.assertCountEqual(screen(3530), ["Проигрыш", "01:00"])
        self.assertCountEqual(screen(9129), ["Проигрыш", "00:05"])
        self.assertCountEqual(screen(9130), ["4", "Next"])
        self.assertEqual(screen(9530), ["Next"])
        self.assertEqual(screen(10500), [])
        for word in ("One", "Next"):
            for _, _, label, body in cues:
                if label == word:
                    self.assertIn(r"\pos(960,310)", body)
