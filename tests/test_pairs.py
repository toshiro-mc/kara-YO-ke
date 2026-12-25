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
                now = 730 + index * 100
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
                start = 700 + (number - 1) * 100
                self.assertTrue(any(begin <= start - 30 < end for begin, end, *_ in events))
                self.assertTrue(any(begin == start and r"\kf80" in body
                                    for begin, _, _, _, _, body in events))
                for _, _, _, xy, size, _ in events:
                    self.assertEqual(xy, events[0][3])
                    self.assertEqual(size, self.cues[0][4])
