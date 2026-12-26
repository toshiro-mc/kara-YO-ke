"""Separate a stereo mix while keeping both stems sample-aligned with the input."""
from collections.abc import Callable

import numpy as np

from . import models


def _overlap_add(
    mix: np.ndarray,
    predict: Callable[[np.ndarray], np.ndarray],
    hop: int,
    progress: Callable[[float], None],
) -> tuple[np.ndarray, np.ndarray]:
    """Crossfade adjacent vocal estimates, then subtract once from the original."""
    length = mix.shape[1]
    vocals = np.zeros_like(mix, dtype=np.float32)
    window = np.zeros((2, 2 * hop), dtype=np.float32)
    fade = np.sin(np.arange(hop) * (np.pi / (2 * hop))) ** 2
    weights = np.concatenate((fade, 1 - fade)).astype(np.float32)

    # Every sample, including the first and last, gets complementary weights.
    # This checkpoint expects waveform amplitudes without standardization.
    starts = range(-hop, length, hop)
    for i, start in enumerate(starts):
        track = slice(max(start, 0), min(start + 2 * hop, length))
        local = slice(track.start - start, track.stop - start)
        window.fill(0)
        window[:, local] = mix[:, track]
        estimate = predict(window)
        if estimate.shape != window.shape or not np.isfinite(estimate).all():
            raise RuntimeError("При разделении дорожек получен некорректный звук.")
        vocals[:, track] += estimate[:, local] * weights[local]
        progress((i + 1) / len(starts))

    backing = mix - vocals
    # Prevent clipping when writing PCM without changing the stereo image.
    peak = max(backing.max(), -backing.min())
    if peak > 0.98:
        backing *= 0.98 / peak
    return backing, vocals


def separate(
    mix: np.ndarray, device: str, progress: Callable[[float], None]
) -> tuple[np.ndarray, np.ndarray]:
    """Return instrumental, vocals as 44.1 kHz float32 arrays shaped (2, samples)."""
    if mix.ndim != 2 or mix.shape[0] != 2 or not mix.shape[1] or not np.isfinite(mix).all():
        raise ValueError("Для разделения нужен непустой стереосигнал без повреждений.")
    progress(0.0)

    import torch
    from .roformer import CHUNK, VocalSeparator

    checkpoint = models.ROOT / models.WEIGHTS[models.SEPARATOR][0]
    separator = VocalSeparator(checkpoint, device)

    def predict(window):
        return separator(torch.from_numpy(window).to(device)).cpu().numpy()

    return _overlap_add(mix, predict, CHUNK // 2, progress)
