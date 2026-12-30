"""Conversion and re-rendering. Only publish completed results."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
import gc
import os
from pathlib import Path
import platform
import shutil
import sys
from uuid import uuid4
import warnings

from . import i18n, models
from .alignment import align, read_lyrics
from .audio import RATE, decode, metadata, mono16, save_wav
from .backgrounds import slideshow
from .package import MAX_SLIDES, pack
from .recognition import recognize
from .render import render
from .separation import separate
from .timeline import Project

Progress = Callable[[int, str], None]


@contextmanager
def _workspace(output: Path) -> Iterator[Path]:
    # Windows renames preserve the source ACL. Use a normal child directory
    # so published files inherit the destination's permissions, not the
    # owner-only permissions of Python's TemporaryDirectory.
    work = output / f".karaoke-{uuid4().hex}"
    work.mkdir(mode=0o755)
    try:
        yield work
    finally:
        shutil.rmtree(work)


def _job_images(images: list[Path], duration_ms: int) -> list[Path]:
    from PIL import Image

    if len(images) == 1 and images[0].is_dir():
        images = slideshow(images[0], duration_ms, MAX_SLIDES)
    paths = [image.resolve(strict=True) for image in images]
    for path in paths:
        try:
            with Image.open(path) as src:
                src.verify()
        except (OSError, ValueError, Image.DecompressionBombError) as err:
            raise ValueError(f"Не удалось открыть изображение «{path.name}».") from err
    return paths


def _select_radeon(cuda):
    """Prefer a supported discrete Radeon over a Ryzen integrated GPU."""
    count = cuda.device_count()
    if count < 2:
        return
    for index in range(count):
        props = cuda.get_device_properties(index)
        arch = (getattr(props, "gcnArchName", None) or "").partition(":")[0]
        if arch:
            supported = arch in {"gfx1201", "gfx1200", "gfx1100", "gfx1101"}
        else:
            supported = any(model in props.name.upper() for model in (
                "RX 9070", "RX 9060 XT", "RX 7900 XTX", "RX 7700", "AI PRO R9700", "PRO W7900",
            ))
        if supported:
            cuda.set_device(index)
            return


def _device():
    import torch

    torch.hub.set_dir(str(models.ROOT / "hub"))
    torch.set_num_threads(min(torch.get_num_threads(), 8))
    if sys.platform == "darwin" and platform.machine() == "arm64":
        if os.environ.get("KARAOKE_CPU") != "1" and torch.backends.mps.is_available():
            return "mps"
        return "cpu"
    if not torch.cuda.is_available():
        return "cpu"
    # PyTorch exposes HIP through the CUDA API, including fp16 autocast.
    if torch.version.hip:
        try:
            _select_radeon(torch.cuda)
        except RuntimeError:
            return "cpu"
    return "cuda"


def _run_stage(task, device, progress, start, end, label):
    import torch

    def track(ratio):
        progress(start + int((end - start) * ratio), label + suffix)

    while True:
        backend = "ROCm" if device == "cuda" and torch.version.hip else device.upper()
        suffix = "" if backend == "CUDA" else f" · {backend}"
        track(0)
        try:
            return task(device, track)
        except RuntimeError as error:
            # MPS and ROCm can reject individual operators at runtime, even
            # when available. NVIDIA retains its out-of-memory fallback.
            cuda_oom = backend == "CUDA" and isinstance(error, torch.cuda.OutOfMemoryError)
            if backend not in ("MPS", "ROCm") and not cuda_oom:
                raise
        finally:
            gc.collect()
            if device == "mps":
                torch.mps.empty_cache()
            elif device == "cuda":
                torch.cuda.empty_cache()
        # Release the failed stage (including its traceback) before retrying.
        device = "cpu"


def _publish(temp: Path, output: Path, stem: str, save_project: bool, output_format="mp4") -> Path:
    version = 1
    while True:
        name = stem if version == 1 else f"{stem} ({version})"
        result = output / f"{name}.{output_format}"
        folder = output / f"{name}.karaoke"
        if not result.exists() and (output_format == "kyo" or not folder.exists()):
            break
        version += 1
    if save_project:
        (temp / "project").rename(folder)
    (temp / f"video.{output_format}").rename(result)
    return result


def _export(project, instrumental, images, work, output, stem, output_format, progress, *, new, original=None):
    if output_format == "kyo":
        build, message = pack, "Упаковываю караоке"
    elif output_format == "mp4":
        build, message = render, "Создаю видео"
        if new:
            project.save(work / "project" / "project.json")
        else:
            stem += " (монтаж)"
    else:
        raise ValueError("Неизвестный формат караоке.")
    start = 55 if new else 0
    build(project, instrumental, images, work / f"video.{output_format}", work,
          lambda p: progress(start + int(p * (99 - start)), message),
          **({"original": original} if original and output_format == "kyo" else {}))
    progress(99, "Сохраняю файлы")
    return _publish(work, output, stem, new and output_format == "mp4", output_format)


def convert(source: Path, output: Path, lyrics: Path | None, images: list[Path],
            language: str, model: str, progress: Progress, *, label_language: str | None = None,
            output_format: str = "mp4", include_vocals: bool = False) -> Path:
    if label_language is None:
        label_language = i18n.load_label_language()
    progress(0, "Проверяю файлы")
    source = source.resolve(strict=True)
    supplied = read_lyrics(lyrics) if lyrics else None
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with _workspace(output) as work:
        project_dir = work / "project"
        project_dir.mkdir()
        instrumental = project_dir / "instrumental.wav"
        title, artist = metadata(source)
        mix = decode(source)
        duration = round(mix.shape[1] * 1000 / RATE)
        if duration < 500:
            raise ValueError("Запись слишком короткая для песни.")
        images = _job_images(images, duration)
        progress(1, "Подготавливаю модели")
        device = _device()
        for key in [models.SEPARATOR, "MMS"] + ([] if supplied else [model]):
            models.ensure(key, lambda message: progress(2, message))

        split_end = 30 if supplied else 20
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=r"torchaudio.*deprecated.*")
            backing, vocals = _run_stage(
                lambda gpu, notify: separate(mix, gpu, notify),
                device, progress, 3, split_end, "Отделяю вокал от музыки",
            )
        del mix
        save_wav(instrumental, backing)
        voice = mono16(vocals)
        del backing, vocals

        if supplied:
            sections = [(0, (len(voice) + 319) // 320, supplied)]
        else:
            sections, language = _run_stage(
                lambda gpu, notify: recognize(voice, model, models.ROOT, language, gpu, notify),
                device, progress, split_end, 42, "Распознаю слова",
            )
        words = _run_stage(
            lambda gpu, notify: align(voice, sections, language, gpu, duration, notify),
            device, progress, split_end if supplied else 42, 55, "Сверяю слова с вокалом",
        )
        project = Project(title, artist, duration, words, list(map(str, images)), label_language)
        return _export(project, instrumental, images, work, output, f"{source.stem} (караоке)",
                       output_format, progress, new=True, original=source if include_vocals else None)


def rerender(path: Path, output: Path | None, images: list[Path] | None, progress: Progress,
             *, label_language: str | None = None, output_format: str = "mp4",
             original: Path | None = None) -> Path:
    path = path.resolve(strict=True)
    if path.is_dir():
        path = path / "project.json"
    project = Project.load(path)
    if label_language is not None:
        project = replace(project, label_language=label_language)
    output = (output or path.parent.parent).resolve()
    output.mkdir(parents=True, exist_ok=True)
    pictures = _job_images(list(map(Path, project.images)) if images is None else images, project.duration_ms)
    instrumental = (path.parent / "instrumental.wav").resolve(strict=True)
    with _workspace(output) as work:
        return _export(project, instrumental, pictures, work, output, path.parent.stem,
                       output_format, progress, new=False, original=original)
