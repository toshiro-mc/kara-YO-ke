import unittest

import numpy as np

from karaoke import models
from karaoke.separation import _overlap_add


def _predict(window):
    return 0.25 * window


class SeparationTests(unittest.TestCase):
    def test_local_checkpoint_and_stereo_reconstruction(self):
        # Optional integration test for prepared installations. Never download weights.
        path = models.ROOT / models.WEIGHTS[models.SEPARATOR][0]
        if not path.is_file():
            self.skipTest("local separator is not installed")
        import torch
        from karaoke.roformer import VocalSeparator

        model = VocalSeparator(path, "cpu")
        silence = torch.zeros(2, 4410)
        torch.testing.assert_close(model(silence), silence)
        signal = torch.randn(2, 4857, generator=torch.Generator().manual_seed(7)) * 0.1
        vocals = model(signal)
        self.assertEqual(vocals.shape, signal.shape)
        self.assertTrue(torch.isfinite(vocals).all())
        self.assertGreater(vocals.abs().max().item(), 0)

    def test_overlap_preserves_timing_and_gain(self):
        rng = np.random.default_rng(42)
        hop = 32
        for size in (1, 31, 32, 33, 63, 64, 65, 747):
            with self.subTest(samples=size):
                mix = rng.uniform(-0.4, 0.4, (size, 2)).astype(np.float32).T
                progress = []
                music, vocals = _overlap_add(mix, _predict, hop, progress.append)
                np.testing.assert_allclose(music + vocals, mix, atol=1e-7)
                np.testing.assert_allclose(vocals, mix * 0.25, atol=1e-7)
                np.testing.assert_allclose(music, mix * 0.75, atol=1e-7)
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

    def test_bad_mask_is_rejected(self):
        for bad in (np.zeros((2, 15)), np.full((2, 16), np.nan)):
            with self.assertRaises(RuntimeError):
                _overlap_add(np.zeros((2, 25)), lambda _: bad, 8, lambda _: None)

    def test_peak_protection_after_subtraction(self):
        mix = np.array([[0.7] * 45, [-0.35] * 45], dtype=np.float32)
        backing, vocals = _overlap_add(mix, lambda x: -x, 8, lambda _: None)
        np.testing.assert_allclose(vocals, -mix, atol=1e-7)
        # Two float32 crossfades plus the final gain may round by a few ULPs.
        np.testing.assert_allclose(backing[0], 0.98, atol=1e-6)
        np.testing.assert_allclose(backing[1], -0.49, atol=1e-6)
