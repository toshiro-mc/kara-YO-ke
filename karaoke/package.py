"""Portable .kyo songs. Only the small manifest is needed for a library scan."""

from contextlib import contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Callable
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from PIL import Image

from .render import HEIGHT, WIDTH, _photo
from .timeline import COUNTDOWN_SECONDS, TITLE_MS, Project, Word, validate_metadata_fields

MIB = 1024 * 1024
MAX_TEXT = 512
MAX_SIZE = 256 * MIB
MAX_SLIDES = 128
MAX_DURATION_MS = 2 * 60 * 60 * 1000
MAX_PAD_MS = TITLE_MS + COUNTDOWN_SECONDS * 1000
AUDIO = "instrumental.opus"
ORIGINAL = "original.opus"
INVALID = "Не удалось открыть файл караоке."
TOO_LARGE = "Превышен допустимый размер караоке."


def _slides(count):
    return [f"slide{i}.jpg" for i in range(count)]


def _encode(source, destination, duration_ms, progress, *, wav=False):
    from imageio_ffmpeg import get_ffmpeg_exe

    # Both tracks start at the recording's first sample. Discard input timestamps
    # and keep exactly 48 samples per project millisecond, before any lead-in.
    args = [
        get_ffmpeg_exe(), "-nostdin", "-v", "error", "-progress", "pipe:1",
        *(["-f", "wav"] if wav else []),
        "-protocol_whitelist", "file,pipe", "-i", str(source.resolve()), "-map", "0:a:0",
        "-map_metadata", "-1", "-map_metadata:s:a:0", "-1", "-map_chapters", "-1",
        "-af", f"aresample=48000,asetpts=N/SR/TB,apad,atrim=end_sample={duration_ms * 48}",
        "-ac", "2", "-ar", "48000",
        "-c:a", "libopus", "-b:a", "192k", "-f", "opus", str(destination),
    ]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=flags) as process:
        try:
            for line in process.stdout:
                key, _, value = line.strip().partition(b"=")
                if key == b"out_time_us" and value.isdigit():
                    progress(min(1.0, int(value) / (duration_ms * 1000)))
            if process.wait():
                raise RuntimeError("Не удалось сжать фонограмму.")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def pack(project: Project, instrumental: Path, images: list[Path], destination: Path,
         work: Path, progress: Callable[[float], None], *, original: Path | None = None) -> None:
    """Build inside a private staging directory. Include only selected metadata, never source paths."""
    if len(images) > MAX_SLIDES or project.duration_ms > MAX_DURATION_MS:
        raise ValueError(TOO_LARGE)
    progress(0)
    slides = _slides(len(images))
    data = asdict(project)
    raw_meta = data.pop("metadata", None)
    if project.metadata_fields is None:
        data.pop("metadata_fields")
    data.update(version=1, pad_ms=project.pad_ms, images=slides)
    for key in ("title", "artist"):
        data[key] = " ".join(data[key].split())
    if raw_meta:
        # A long optional tag such as a comment must not invalidate the song.
        cleaned_meta = {
            " ".join(str(k).split()): " ".join(str(v).split())[:MAX_TEXT]
            for k, v in raw_meta.items()
            if str(k).strip() and v is not None and str(v).strip()
        }
        # Avoid duplicating top-level title/artist already stored in manifest.json.
        for key in ("title", "artist"):
            if cleaned_meta.get(key) == data[key]:
                cleaned_meta.pop(key, None)
        if cleaned_meta:
            data["metadata"] = cleaned_meta
    lyrics = data.pop("words")
    tracks = {AUDIO: instrumental}
    if original is not None:
        tracks[ORIGINAL] = original
        data["original"] = ORIGINAL
    weight = .75 if slides else .95
    for i, (name, source) in enumerate(tracks.items()):
        _encode(source, work / name, project.duration_ms,
                lambda p, i=i: progress(weight * (i + p) / len(tracks)), wav=name == AUDIO)
    with ZipFile(destination, "x") as archive:
        archive.writestr("manifest.json", json.dumps(data, ensure_ascii=False))
        archive.writestr("lyrics.json", json.dumps(lyrics, ensure_ascii=False, separators=(",", ":")))
        for name in tracks:
            archive.write(work / name, name)
        for i, (path, name) in enumerate(zip(images, slides)):
            with archive.open(name, "w") as out:
                _photo(path).save(out, format="JPEG", quality=90)
            progress(weight + .2 * (i + 1) / len(slides))
            if destination.stat().st_size > MAX_SIZE:
                raise ValueError(TOO_LARGE)
    read_project(destination)  # Only publish files that the player can load.
    progress(1)


def _text(value):
    return (isinstance(value, str) and len(value) <= MAX_TEXT
            and all(c >= " " and not "\ud800" <= c <= "\udfff" for c in value))


@contextmanager
def _open(path: Path):
    """v1 stores already encoded files verbatim and permits only generated names."""
    if path.stat().st_size > MAX_SIZE:
        raise ValueError(TOO_LARGE)
    try:
        with ZipFile(path) as archive:
            entries = archive.infolist()
            has_original = any(item.orig_filename == ORIGINAL for item in entries)
            slide_count = len(entries) - 3 - int(has_original)
            if not 0 <= slide_count <= MAX_SLIDES:
                raise ValueError(INVALID)
            slides = _slides(slide_count)
            limits = {"manifest.json": 65536, "lyrics.json": 2 * MIB, AUDIO: MAX_SIZE,
                      **dict.fromkeys(slides, 4 * MIB)}
            if has_original:
                limits[ORIGINAL] = MAX_SIZE
            for item in entries:
                if (item.compress_type != ZIP_STORED or item.flag_bits & 1
                        or not 0 < item.file_size == item.compress_size <= limits.pop(item.orig_filename)):
                    raise ValueError(INVALID)
            data = json.loads(archive.read("manifest.json").decode("utf-8"))
            if (type(data["version"]) is not int or data["version"] != 1 or data["images"] != slides
                    or ("original" in data) != has_original or (has_original and data["original"] != ORIGINAL)
                    or not _text(data["title"]) or not _text(data["artist"])
                    or data["label_language"] not in ("ru", "en")
                    or type(data["duration_ms"]) is not int or not 0 < data["duration_ms"] <= MAX_DURATION_MS
                    or type(data["pad_ms"]) is not int or not 0 <= data["pad_ms"] <= MAX_PAD_MS):
                raise ValueError(INVALID)
            validate_metadata_fields(data.get("metadata_fields"))
            meta = data.get("metadata")
            if meta is not None and (
                not isinstance(meta, dict) or len(meta) > 32
                or any(not _text(k) or not _text(v) for k, v in meta.items())
            ):
                raise ValueError(INVALID)
            yield archive, data
    except (BadZipFile, KeyError, TypeError, ValueError, RecursionError, NotImplementedError,
            Image.DecompressionBombError) as exc:
        raise ValueError(INVALID) from exc


def read_info(path: Path) -> tuple[str, str, int]:
    with _open(path) as (_, data):
        return data["title"], data["artist"], data["duration_ms"] + data["pad_ms"]


def _project(archive, data):
    records = json.loads(archive.read("lyrics.json").decode("utf-8"))
    if not isinstance(records, list) or len(records) > 20000:
        raise ValueError(INVALID)
    words = [Word(**item) for item in records]
    if any(not _text(w.text) or type(w.line_end) is not bool for w in words):
        raise ValueError(INVALID)
    project = Project(data["title"], data["artist"], data["duration_ms"], words,
                      data["images"], data["label_language"],
                      metadata=dict(data.get("metadata") or {}),
                      metadata_fields=data.get("metadata_fields"))
    if project.pad_ms != data["pad_ms"]:
        raise ValueError(INVALID)
    return project


def read_project(path: Path) -> Project:
    with _open(path) as (archive, data):
        return _project(archive, data)


def _copy_audio(archive, target, member=AUDIO):
    with archive.open(member) as src, target.open("xb") as dst:
        head = src.read(64)
        # A KYO audio track starts with a single stereo Opus identification packet.
        if (len(head) != 64 or not head.startswith(b"OggS\x00\x02")
                or head[26:38] != b"\x01\x13OpusHead\x01\x02" or head[46] != 0):
            raise ValueError(INVALID)
        dst.write(head)
        shutil.copyfileobj(src, dst)


def extract_audio(path: Path, target: Path):
    """Copy only the instrumental, without loading the vocals, lyrics or slides."""
    with _open(path) as (archive, _):
        _copy_audio(archive, target)


def unpack(path: Path, directory: Path, *, include_original: bool = False) -> tuple[Project, Path, list[Path]]:
    """Materialize media in the caller's empty temporary directory, never overwrite."""
    with _open(path) as (archive, data):
        project = _project(archive, data)
        audio = directory / AUDIO
        pictures = [directory / name for name in project.images]
        _copy_audio(archive, audio)
        if include_original and "original" in data:
            _copy_audio(archive, directory / ORIGINAL, ORIGINAL)
        for target in pictures:
            with archive.open(target.name) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            with Image.open(target, formats=["JPEG"]) as image:
                if image.size != (WIDTH, HEIGHT):
                    raise ValueError(INVALID)
        return project, audio, pictures
