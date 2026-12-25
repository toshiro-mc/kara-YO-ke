import unittest

import numpy as np

from karaoke.separation import _overlap_add


def _predict(window):
    return np.stack((0.75 * window, 0.25 * window))


class SeparationTests(unittest.TestCase):
    def test_overlap_preserves_timing_and_gain(self):
        rng = np.random.default_rng(42)
        hop = 32
        for size in (1, 31, 32, 33, 63, 64, 65, 747):
            with self.subTest(samples=size):
                mix = rng.uniform(-0.4, 0.4, (size, 2)).astype(np.float32).T
                progress = []
                music, vocals = _overlap_add(mix, _predict, hop, progress.append)
                np.testing.assert_allclose(music + vocals, mix, atol=1e-7)
                np.testing.assert_allclose(vocals, (mix - mix.mean()) * 0.25, atol=1e-7)
                self.assertEqual(progress, sorted(set(progress)))
                self.assertEqual(progress[-1], 1.0)

    def test_silence_and_out_of_phase_stereo(self):
        for mix in (np.zeros((2, 80)), np.array([[0.5, 0], [-0.5, 0]])):
            music, vocals = _overlap_add(mix, _predict, 8, lambda _: None)
            np.testing.assert_allclose(music + vocals, mix, atol=1e-7)

    def test_cancellation_reaches_caller(self):
        def cancel(_):
            raise InterruptedError()

        with self.assertRaises(InterruptedError):
            _overlap_add(np.zeros((2, 500)), _predict, 8, cancel)
