"""Audio IO uses the same private FFmpeg binary as the video encoder."""

import os
from pathlib import Path
import re
import subprocess
import wave

from imageio_ffmpeg import get_ffmpeg_exe
import numpy as np


RATE = 44100


def metadata(path: Path) -> tuple[str, str]:
    parts = re.split(r"\s+[-–—]\s+", path.stem, maxsplit=1)
    title, artist = parts[-1], (parts[0] if len(parts) == 2 else "")
    try:
        # Ogg stores tags on the audio stream. Ignore chapter titles.
        proc = subprocess.run(
            [get_ffmpeg_exe(), "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
             "-i", str(path.resolve()), "-map_metadata", "0", "-map_metadata", "0:s:a:0",
             "-map_chapters", "-1", "-f", "ffmetadata", "-"],
            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            check=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return title, artist

    # FFmetadata escapes special characters and embedded newlines with a backslash.
    data = proc.stdout.decode("utf-8", errors="replace")
    tags = {}
    for key, value in re.findall(r"^(title|artist)=((?:[^\\\n]|\\.)*)", data, re.I | re.M | re.S):
        tags[key.lower()] = re.sub(r"\\(.)", r"\1", value, flags=re.S).strip()
    return tags.get("title") or title, tags.get("artist") or artist


def decode(path: Path) -> np.ndarray:
    proc = subprocess.run(
        [get_ffmpeg_exe(), "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
         "-i", str(path.resolve()), "-map", "0:a:0", "-ac", "2", "-ar", str(RATE),
         "-f", "f32le", "-"],
        capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if proc.returncode or not proc.stdout:
        raise ValueError(f"Не удалось прочитать аудиодорожку «{path.name}». Проверьте формат файла.")
    return np.frombuffer(proc.stdout, dtype="<f4").reshape(-1, 2).T.copy()


def save_wav(path: Path, audio: np.ndarray):
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(RATE)
        stream.writeframes(np.rint(audio.T.clip(-1, 1) * 32767).astype("<i2").tobytes())


def mono16(vocals: np.ndarray) -> np.ndarray:
    import torch
    from torchaudio.functional import resample

    mono = torch.from_numpy(vocals.mean(axis=0))
    result = resample(mono, RATE, 16000).numpy()
    peak = float(np.max(np.abs(result)))
    if peak < 0.0001:
        raise ValueError("В записи не обнаружен вокал.")
    return result * (0.95 / peak)
