"""Audio IO uses the same private FFmpeg binary as the video encoder."""

from collections.abc import Iterable, Mapping
import math
import os
from pathlib import Path
import re
import subprocess
import wave

from imageio_ffmpeg import get_ffmpeg_exe
import numpy as np


RATE = 44100
VOCAL_TRACK_MIN_DB = -30.0
VOCAL_TRACK_MAX_DB = 0.0
DEFAULT_METADATA_FIELDS: tuple[str, ...] = ("title", "artist", "year", "album")
METADATA_FFMPEG_KEYS: dict[str, str] = {
    "title": "title",
    "artist": "artist",
    "year": "date",
    "date": "date",
    "album": "album",
    "album_artist": "album_artist",
    "genre": "genre",
    "track": "track",
    "disc": "disc",
    "composer": "composer",
    "comment": "comment",
}


def _extract_year(value: str) -> str:
    match = re.search(r"\b(\d{4})\b", value)
    return match.group(1) if match else value.strip()


def parse_metadata_fields(spec: str | Iterable[str] | None) -> tuple[str, ...]:
    """Normalize a metadata field list or comma-separated string into canonical names."""
    if spec is None:
        return DEFAULT_METADATA_FIELDS
    if isinstance(spec, str):
        raw = [part.strip().lower() for part in spec.split(",") if part.strip()]
        if not raw or raw in (["none"], ["off"]):
            return ()
    else:
        raw = [str(part).strip().lower() for part in spec if str(part).strip()]
        if raw in (["none"], ["off"]):
            return ()
    fields: list[str] = []
    for name in raw:
        if name not in METADATA_FFMPEG_KEYS:
            supported = ", ".join(METADATA_FFMPEG_KEYS)
            raise ValueError(f"Неизвестное поле метаданных «{name}». Доступные: {supported}.")
        if name not in fields:
            fields.append(name)
    return tuple(fields)


def parse_vocal_tracks(spec: str | bool | float | Iterable[float | int] | None) -> tuple[float, ...]:
    """Parse extra MP4 vocal-track attenuation levels in dB (e.g. '-7.5;0' -> (-7.5, 0.0))."""
    if spec is None or spec is False:
        return ()
    if spec is True:
        return (0.0,)
    if isinstance(spec, str):
        stripped = spec.strip()
        if not stripped or stripped.lower() in ("none", "off", "false"):
            return ()
        tokens: list[object] = [part.strip() for part in re.split(r"[;,]", stripped)]
    elif isinstance(spec, (float, int)):
        tokens = [spec]
    elif isinstance(spec, Iterable) and not isinstance(spec, Mapping):
        tokens = list(spec)
    else:
        raise ValueError("Укажите уровень вокала в дБ или список уровней.")
    levels: list[float] = []
    for token in tokens:
        if isinstance(token, bool):
            raise ValueError("Недопустимый уровень громкости вокала.")
        try:
            db = float(token)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Недопустимый уровень громкости вокала «{token}».") from exc
        if not math.isfinite(db) or not (VOCAL_TRACK_MIN_DB <= db <= VOCAL_TRACK_MAX_DB):
            raise ValueError(
                f"Уровень вокала «{token}» должен быть от {VOCAL_TRACK_MIN_DB:g} до {VOCAL_TRACK_MAX_DB:g} дБ."
            )
        if db == 0.0:
            db = 0.0
        if db not in levels:
            levels.append(db)
    return tuple(levels)


def read_tags(path: Path) -> dict[str, str]:
    """Read source container tags via FFmpeg, falling back to filename for title/artist."""
    parts = re.split(r"\s+[-–—]\s+", path.stem, maxsplit=1)
    fallback_title, fallback_artist = parts[-1], (parts[0] if len(parts) == 2 else "")
    tags: dict[str, str] = {}
    try:
        # Ogg stores tags on the audio stream. Ignore chapter titles.
        proc = subprocess.run(
            [get_ffmpeg_exe(), "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
             "-i", str(path.resolve()), "-map_metadata", "0", "-map_metadata", "0:s:a:0",
             "-map_chapters", "-1", "-f", "ffmetadata", "-"],
            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            check=True, timeout=15,
        )
        # FFmetadata escapes special characters and embedded newlines with a backslash.
        data = proc.stdout.decode("utf-8", errors="replace")
        for key, value in re.findall(r"^([A-Za-z0-9_.-]+)=((?:[^\\\n]|\\.)*)", data, re.M | re.S):
            cleaned = re.sub(r"\\(.)", r"\1", value, flags=re.S).strip()
            if cleaned:
                tags[key.lower()] = cleaned
    except (OSError, subprocess.SubprocessError):
        pass

    tags["title"] = tags.get("title") or fallback_title
    artist = tags.get("artist") or fallback_artist
    if artist:
        tags["artist"] = artist
    if "year" not in tags and "date" in tags:
        year = _extract_year(tags["date"])
        if year:
            tags["year"] = year
    return tags


def metadata(path: Path) -> tuple[str, str]:
    tags = read_tags(path)
    return tags.get("title", ""), tags.get("artist", "")


def extract_cover(path: Path, destination: Path) -> Path | None:
    """Extract embedded cover art from an audio file as PNG, or return None if absent."""
    from PIL import Image

    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [
                get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-protocol_whitelist", "file,pipe", "-i", str(path.resolve()),
                "-map", "0:v:disp:attached_pic:0", "-frames:v", "1", "-c:v", "png",
                "-update", "1", str(destination.resolve()),
            ],
            capture_output=True, creationflags=flags, timeout=15,
        )
        if proc.returncode or not destination.is_file() or destination.stat().st_size == 0:
            destination.unlink(missing_ok=True)
            return None
        with Image.open(destination) as img:
            img.verify()
        return destination
    except (OSError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError):
        destination.unlink(missing_ok=True)
        return None


def resolve_mp4_metadata(
    source_tags: Mapping[str, str],
    fields: Iterable[str],
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build FFmpeg `-metadata` key/value pairs from source tags and explicit overrides."""
    def normalized(tags):
        return {str(k).strip().lower(): str(v).strip() for k, v in tags.items()
                if v is not None and str(v).strip()}

    merged = normalized(source_tags)
    explicit = normalized(overrides or {})
    # A source date may have produced a derived year. Both share the same MP4 tag.
    if "date" in explicit or "year" in explicit:
        merged.pop("year", None)
        merged.pop("date", None)
    merged.update(explicit)

    resolved: dict[str, str] = {}
    for field in parse_metadata_fields(fields):
        if field == "year":
            raw = merged.get("year") or merged.get("date", "")
            value = _extract_year(raw) if raw else ""
        elif field == "date":
            value = merged.get("date") or merged.get("year", "")
        else:
            value = merged.get(field, "")
        if value:
            resolved[METADATA_FFMPEG_KEYS[field]] = value
    return resolved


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
