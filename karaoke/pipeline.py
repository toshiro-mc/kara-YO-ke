"""Conversion and re-rendering. Only publish completed results."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
import gc
from pathlib import Path
import shutil
from uuid import uuid4
import warnings

from . import i18n, models
from .alignment import align, read_lyrics
from .audio import RATE, decode, metadata, mono16, save_wav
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


def _job_images(images: list[Path]) -> list[Path]:
    from PIL import Image

    paths = [image.resolve(strict=True) for image in images]
    for path in paths:
        try:
            with Image.open(path) as src:
                src.verify()
        except (OSError, ValueError, Image.DecompressionBombError) as err:
            raise ValueError(f"Не удалось открыть изображение «{path.name}».") from err
    return paths


def _device():
    import torch

    torch.hub.set_dir(str(models.ROOT / "hub"))
    torch.set_num_threads(min(torch.get_num_threads(), 8))
    return "cuda" if torch.cuda.is_available() else "cpu"


def _run_stage(task, device, progress, start, end, label):
    import torch

    def track(ratio):
        progress(start + int((end - start) * ratio), label + (" · CPU" if device == "cpu" else ""))

    track(0)
    try:
        try:
            return task(device, track)
        except torch.cuda.OutOfMemoryError:
            if device != "cuda":
                raise
            device = "cpu"
        gc.collect()
        torch.cuda.empty_cache()
        track(0)
        return task(device, track)
    finally:
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def _publish(temp: Path, output: Path, stem: str, save_project: bool) -> Path:
    version = 1
    while True:
        name = stem if version == 1 else f"{stem} ({version})"
        video = output / f"{name}.mp4"
        folder = output / f"{name}.karaoke"
        if not video.exists() and not folder.exists():
            break
        version += 1
    if save_project:
        (temp / "project").rename(folder)
    (temp / "video.mp4").rename(video)
    return video


def convert(source: Path, output: Path, lyrics: Path | None, images: list[Path],
            language: str, model: str, progress: Progress, *, label_language: str | None = None) -> Path:
    if label_language is None:
        label_language = i18n.load_label_language()
    progress(0, "Проверяю файлы")
    source = source.resolve(strict=True)
    images = _job_images(images)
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
        project.save(project_dir / "project.json")
        render(project, instrumental, images, work / "video.mp4", work,
               lambda p: progress(55 + int(p * 44), "Создаю видео"))
        progress(99, "Сохраняю файлы")
        return _publish(work, output, f"{source.stem} (караоке)", True)


def rerender(path: Path, output: Path | None, images: list[Path] | None, progress: Progress,
             *, label_language: str | None = None) -> Path:
    path = path.resolve(strict=True)
    if path.is_dir():
        path = path / "project.json"
    project = Project.load(path)
    if label_language is not None:
        project = replace(project, label_language=label_language)
    output = (output or path.parent.parent).resolve()
    output.mkdir(parents=True, exist_ok=True)
    pictures = _job_images(list(map(Path, project.images)) if images is None else images)
    instrumental = (path.parent / "instrumental.wav").resolve(strict=True)
    with _workspace(output) as work:
        render(project, instrumental, pictures, work / "video.mp4", work,
               lambda p: progress(int(p * 99), "Создаю видео"))
        return _publish(work, output, path.parent.stem + " (монтаж)", False)
