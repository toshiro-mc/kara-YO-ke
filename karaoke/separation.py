"""Separate a stereo mix while keeping both stems sample-aligned with the input."""

from collections.abc import Callable

import numpy as np


def _overlap_add(
    mix: np.ndarray,
    predict: Callable[[np.ndarray], np.ndarray],
    hop: int,
    progress: Callable[[float], None],
) -> tuple[np.ndarray, np.ndarray]:
    # A single gain for the whole song keeps quiet passages and stereo balance intact.
    mono = mix.mean(axis=0)
    center = mono.mean()
    scale = mono.std()
    if scale < 1e-7:  # Includes stereo mixes with opposite polarities.
        scale = max(mix.std(), 1e-7)
    del mono

    length = mix.shape[1]
    stems = np.zeros((2, 2, length), dtype=np.float32)
    window = np.zeros((2, 2 * hop), dtype=np.float32)
    fade = np.sin(np.arange(hop) * (np.pi / (2 * hop))) ** 2
    weights = np.concatenate((fade, 1 - fade)).astype(np.float32)

    # Center the first window at sample zero. Each real sample, including the
    # last one in a short tail, receives two predictions with weights summing to 1.
    starts = range(-hop, length, hop)
    for i, start in enumerate(starts):
        track = slice(max(start, 0), min(start + 2 * hop, length))
        local = slice(track.start - start, track.stop - start)
        window.fill(0)
        np.subtract(mix[:, track], center, out=window[:, local])
        window[:, local] /= scale
        estimate = predict(window)
        stems[:, :, track] += estimate[:, :, local] * weights[local]
        progress((i + 1) / len(starts))

    stems *= scale
    stems[0] += center
    for stem in stems:
        peak = max(stem.max(), -stem.min())
        if not np.isfinite(peak):
            raise RuntimeError("При разделении дорожек получен некорректный звук.")
        if peak > 0.98:
            stem *= 0.98 / peak
    return stems[0], stems[1]


def separate(
    mix: np.ndarray, device: str, progress: Callable[[float], None]
) -> tuple[np.ndarray, np.ndarray]:
    """Return instrumental, vocals as 44.1 kHz float32 arrays shaped (2, samples)."""
    if mix.ndim != 2 or mix.shape[0] != 2 or not mix.shape[1] or not np.isfinite(mix).all():
        raise ValueError("Для разделения нужен непустой стереосигнал без повреждений.")
    progress(0.0)

    import torch
    from torchaudio.pipelines import HDEMUCS_HIGH_MUSDB_PLUS as bundle

    model = bundle.get_model().to(device).eval()
    voice = model.sources.index("vocals")
    backing = [i for i in range(len(model.sources)) if i != voice]

    @torch.inference_mode()
    def predict(window: np.ndarray) -> np.ndarray:
        sources = model(torch.from_numpy(window[None]).to(device))[0]
        # Sum the estimated instruments directly to avoid adding the separation
        # residual (including traces of singing) back to the karaoke track.
        return torch.stack((sources[backing].sum(0), sources[voice])).cpu().numpy()

    return _overlap_add(mix, predict, 5 * bundle.sample_rate, progress)
