"""Export an unpadded backing track or a standalone karaoke video."""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
import shutil
import subprocess

from imageio_ffmpeg import get_ffmpeg_exe

from . import package
from .audio import METADATA_FFMPEG_KEYS, parse_vocal_tracks, resolve_mp4_metadata
from .pipeline import _workspace
from .render import render


@contextmanager
def _export_file(destination: Path, overwrite: bool):
    """Keep the original file intact until a complete export is ready."""
    if not overwrite and destination.exists():
        raise FileExistsError(destination)
    with _workspace(destination.parent) as work:
        result = work / ("export" + destination.suffix.lower())
        yield result
        # A file may have appeared since the dialog closed.
        if overwrite:
            result.replace(destination)
        elif os.name == "nt":
            result.rename(destination)
        else:
            os.link(result, destination)


def export_instrumental(source: Path, destination: Path, *, overwrite=False):
    kyo = source.suffix.lower() == ".kyo"
    original = ".opus" if kyo else ".wav"
    extension = destination.suffix.lower()
    if source.suffix.lower() not in (".mp4", ".kyo") or extension not in (".mp3", original):
        raise ValueError("Неподдерживаемый формат минуса.")
    with _export_file(destination, overwrite) as result:
        if kyo:
            backing = result if extension == original else result.parent / package.AUDIO
            package.extract_audio(source, backing)
        else:
            backing = source.with_suffix(".karaoke") / "instrumental.wav"
            if not backing.is_file():
                raise ValueError("В папке проекта не найден instrumental.wav.")
            if destination.exists() and destination.samefile(backing):
                raise ValueError("Выберите другое имя для копии минуса.")
        if extension == ".mp3":
            proc = subprocess.run([
                get_ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
                "-f", "ogg" if kyo else "wav", "-i", str(backing.resolve()), "-map", "0:a:0",
                "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", "320k", str(result.resolve()),
            ], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if proc.returncode:
                raise RuntimeError("Не удалось создать MP3.")
        elif not kyo:
            shutil.copyfile(backing, result)


def export_video(source: Path, destination: Path, *, overwrite=False,
                 progress: Callable[[float], None] = lambda _: None,
                 vocal_tracks: str | bool | tuple[float, ...] | None = None):
    """Render a KYO without the models or copy an existing MP4 without transcoding."""
    kind = source.suffix.lower()
    if kind not in (".kyo", ".mp4") or destination.suffix.lower() != ".mp4":
        raise ValueError("Неподдерживаемый формат видео.")
    if destination.exists() and destination.samefile(source):
        raise ValueError("Выберите другое имя для копии видео.")
    tracks = parse_vocal_tracks(vocal_tracks)
    if kind == ".mp4" and tracks:
        raise ValueError("При копировании MP4 нельзя добавить вокальные дорожки.")
    with _export_file(destination, overwrite) as result:
        progress(0)
        if kind == ".kyo":
            project, backing, slides = package.unpack(
                source, result.parent, include_original=bool(tracks),
            )
            original = result.parent / package.ORIGINAL
            if tracks and not original.is_file():
                raise ValueError("В этом KYO нет оригинальной записи с вокалом.")
            meta = {
                "title": project.title,
                **({"artist": project.artist} if project.artist else {}),
                **project.metadata,
            }
            fields = project.metadata_fields
            if fields is None:
                # Legacy KYO files carry display names without an export selection.
                fields = [key for key in meta if key in METADATA_FFMPEG_KEYS]
            project = replace(project, metadata=resolve_mp4_metadata(meta, fields))
            render(
                project, backing, slides, result, result.parent,
                lambda p: progress(.02 + .98 * p), prepared_images=True,
                original=original if tracks else None, vocal_tracks=tracks,
            )
        else:
            size = source.stat().st_size
            with source.open("rb") as src, result.open("xb") as dst:
                while chunk := src.read(1024 * 1024):
                    dst.write(chunk)
                    progress(min(.99, dst.tell() / max(1, size)))
            progress(1)
