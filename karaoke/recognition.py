"""Offline transcription, with boundaries chosen on the isolated voice."""

from collections.abc import Callable
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import numpy as np

from .alignment import Lyric, parse_lyrics


def vocal_sections(voice: np.ndarray) -> list[tuple[int, int]]:
    """Trim long instrumental breaks and cut at quiet spots, in 20 ms frames."""
    padded = np.pad(voice, (0, -len(voice) % 320))
    power = np.mean(padded.reshape(-1, 320) ** 2, axis=1)
    db = 10 * np.log10(np.maximum(power, 1e-8))
    threshold = max(-45, np.percentile(db, 95) - 24)
    active = np.flatnonzero(db > threshold)
    if not active.size:
        return []
    # Prevent a stray drum hit from splitting the intro into its own chunk.
    groups = np.split(active, np.flatnonzero(np.diff(active) > 200) + 1)
    smooth = np.convolve(db, np.ones(15) / 15, mode="same")
    windows = []
    for group in groups:
        if len(group) < 8:
            continue
        start = max(0, int(group[0]) - 15)
        end = min(len(db), int(group[-1]) + 16)
        while end - start > 1200:
            # Leave at least 7 s for the next chunk. Slightly favour longer
            # windows when there are several comparable breaks.
            lo, hi = start + 600, min(start + 1100, end - 350)
            cost = smooth[lo:hi] - np.linspace(0, 3, hi - lo)
            cut = lo + int(cost.argmin())
            windows.append((start, cut))
            start = cut
        windows.append((start, end))
    return windows


def _padding_artifact(text: str, segments: list[dict], audio: np.ndarray) -> bool:
    """Reject multiword captions hallucinated over short bursts of instrumental bleed."""
    # Whisper pads to 30 seconds. On nearly silent windows it can confidently
    # label the entire padding as speech. Keep genuine short calls and any
    # transcript supported by timing inside the actual window.
    if len(text.split()) < 2 or any(s["end"] <= len(audio) / 16000 + 1 for s in segments):
        return False
    frames = audio[:len(audio) // 320 * 320].reshape(-1, 320)
    power = np.mean(frames ** 2, axis=1)
    active_seconds = np.count_nonzero(power > 10 ** (-38 / 10)) * 0.02
    # A generous speech rate, with some slack for interjections. Only apply
    # this test to very sparse windows on the peak-normalized vocal track.
    letters = sum(c.isalnum() for c in text)
    return active_seconds < 1 and letters > max(6, 30 * active_seconds)


@contextmanager
def _whisper_model(name: str, root: Path, device: str):
    import whisper

    if device != "mps":
        yield whisper.load_model(name, device=device, download_root=str(root))
        return

    # Move only the networks. Whisper's sparse alignment_heads buffer cannot
    # move to Metal and is unused because MMS handles word timestamps.
    model = whisper.load_model(name, device="cpu", download_root=str(root))
    model.encoder.to("mps")
    model.decoder.to("mps")

    # Whisper runs beam search in Python. Keep its scalar operations on CPU
    # to avoid synchronizing Metal for every candidate of every token.
    def on_cpu(module, inputs, output):
        return output.cpu()

    # Each token reuses the same immutable features. Cache only the current
    # audio window, otherwise Turbo copies 7.7 MB back to MPS per token.
    @lru_cache(maxsize=1)
    def audio_on_mps(features, beams):
        audio = features.to("mps")
        # Whisper repeats the tokens for beam search but passes just one
        # recording. Avoid broadcasting the cross-attention matrices on MPS.
        if audio.shape[0] == 1 and beams > 1:
            audio = audio.repeat(beams, 1, 1)
        return audio

    def on_mps(module, inputs):
        tokens, features = inputs
        return tokens.to("mps"), audio_on_mps(features, tokens.shape[0])

    model.encoder.register_forward_hook(on_cpu)
    model.decoder.register_forward_pre_hook(on_mps)
    model.decoder.register_forward_hook(on_cpu)
    # PyTorch 2.8 MPS SDPA produces incorrect decoder logits when five beams
    # share one audio input. Whisper's explicit attention still runs on MPS.
    with whisper.model.disable_sdpa():
        yield model


def recognize(voice: np.ndarray, model_name: str, root: Path, language: str,
              device: str, progress: Callable[[float], None]):
    windows = vocal_sections(voice)
    if not windows:
        raise ValueError("Не удалось обнаружить вокал. Проверьте запись.")
    with _whisper_model(model_name, root, device) as model:
        return _transcribe(voice, windows, model, language, device, progress)


def _transcribe(voice, windows, model, language, device, progress):
    import whisper

    lang = None if language == "auto" else language
    sections: list[tuple[int, int, list[Lyric]]] = []
    for i, (start, stop) in enumerate(windows):
        data = np.pad(voice[start * 320:stop * 320], (3200, 4800))
        result = model.transcribe(
            data, language=lang, temperature=0, beam_size=5, verbose=None,
            condition_on_previous_text=False, fp16=device == "cuda",
        )
        text = " ".join(seg["text"].strip() for seg in result["segments"]
                        if seg["avg_logprob"] > -1.3 and seg["compression_ratio"] < 4)
        # Timestamp decoding sometimes stops after a short phrase that follows
        # a long break. Retry that window as text only, trimming quiet edges.
        loud = np.flatnonzero(np.abs(data) > 0.018)
        if loud.size and len(text.split()) < (loud[-1] - loud[0]) / 16000:
            trimmed = data[max(0, loud[0] - 7200):loud[-1] + 8800]
            mel = whisper.log_mel_spectrogram(
                whisper.pad_or_trim(trimmed), n_mels=model.dims.n_mels,
            ).to(device)
            retry = model.decode(mel, whisper.DecodingOptions(
                language=result["language"], beam_size=5, without_timestamps=True,
                fp16=device == "cuda",
            ))
            if (retry.compression_ratio < 3.5 and retry.no_speech_prob < 0.65
                    and len(text) < len(retry.text) and len(retry.text.split()) <= (stop - start) / 5):
                text = retry.text
        progress((i + 1) / len(windows))
        if not any(c.isalnum() for c in text) or _padding_artifact(text, result["segments"], data):
            continue
        items = parse_lyrics(text)
        if len(items) > (stop - start) / 5:
            continue  # runaway repetition
        lang = lang or result["language"]
        sections.append((start, stop, items))
    if not sections:
        raise ValueError("Не удалось распознать слова. Укажите язык или добавьте текст песни.")
    return sections, lang
