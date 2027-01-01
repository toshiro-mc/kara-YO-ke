import unittest

import numpy as np

from karaoke.alignment import estimate_lrc_offset, parse_lyrics_document, parse_lrc


class LrcTests(unittest.TestCase):
    def test_short_clip_search_uses_only_valid_overlapping_slices(self):
        lines = parse_lrc("[00:00.50]Start\n[00:02.00]")
        for frames in (151, 200, 247):
            with self.subTest(frames=frames):
                db = np.full(frames, -60.0, dtype=np.float32)
                db[25:100] = -15.0
                shift, correlation, overlap = estimate_lrc_offset(lines, db)
                self.assertEqual(shift, 0)
                self.assertAlmostEqual(correlation, 1.0, places=5)
                self.assertEqual(overlap, 1.0)

    def test_offset_applies_to_all_lines_and_repeats_even_at_end_of_file(self):
        text = "[00:05] [00:09]First\n[Verse]\n[00:06]Second\n[00:11]\n"
        lines = parse_lrc(text + "[offset:2000]")
        self.assertEqual(lines, parse_lrc("[offset:2000]\n" + text))
        self.assertEqual([(line.start_ms, line.end_ms) for line in lines],
                         [(3000, 4000), (4000, 7000), (7000, 9000)])

    def test_partially_timed_text_preserves_untimed_lyrics(self):
        doc = parse_lyrics_document("[00:01]<00:01>Раз\nДва\n[00:03]Три")
        self.assertIsNone(doc.timed_lines)
        self.assertEqual([word.text for word in doc.lyrics], ["Раз", "Два", "Три"])

    def test_timestamp_inside_plain_text_is_not_an_lrc_prefix(self):
        doc = parse_lyrics_document("Время [12:34]\nВторая строка")
        self.assertIsNone(doc.timed_lines)
        self.assertEqual([word.text for word in doc.lyrics], ["Время", "[12:34]", "Вторая", "строка"])
