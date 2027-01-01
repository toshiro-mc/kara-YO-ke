"""Conversion and re-rendering. Only publish completed results."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
import gc
from pathlib import Path
import queue
import shutil
import threading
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


@dataclass(frozen=True)
class BatchItem:
    source: Path
    output: Path
    lyrics: Path | None
    images: list[Path]
    language: str
    model: str
    label_language: str | None = None
    output_format: str = "mp4"
    include_vocals: bool = False


@dataclass(frozen=True)
class _PreparedSong:
    project: Project
    instrumental: Path
    images: list[Path]
    stem: str
    original: Path | None


@dataclass(frozen=True)
class _StagedJob:
    index: int
    item: BatchItem
    work: Path
    prepared: _PreparedSong


def _make_workspace(output: Path) -> Path:
    # Windows renames preserve the source ACL. Use a normal child directory
    # so published files inherit the destination's permissions, not the
    # owner-only permissions of Python's TemporaryDirectory.
    output.mkdir(parents=True, exist_ok=True)
    work = output / f".karaoke-{uuid4().hex}"
    work.mkdir(mode=0o755)
    return work


@contextmanager
def _workspace(output: Path) -> Iterator[Path]:
    work = _make_workspace(output)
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


def _prepare_song(
    source: Path, work: Path, lyrics: Path | None, images: list[Path],
    language: str, model: str, device: str, progress: Progress, *,
    label_language: str | None = None, include_vocals: bool = False,
) -> _PreparedSong:
    if label_language is None:
        label_language = i18n.load_label_language()
    progress(0, "Проверяю файлы")
    source = source.resolve(strict=True)
    supplied = read_lyrics(lyrics) if lyrics else None
    project_dir = work / "project"
    project_dir.mkdir()
    instrumental = project_dir / "instrumental.wav"
    title, artist = metadata(source)
    mix = decode(source)
    duration = round(mix.shape[1] * 1000 / RATE)
    if duration < 500:
        raise ValueError("Запись слишком короткая для песни.")
    resolved_images = _job_images(images, duration)
    progress(1, "Подготавливаю модели")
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
    project = Project(title, artist, duration, words, list(map(str, resolved_images)), label_language)
    return _PreparedSong(
        project=project,
        instrumental=instrumental,
        images=resolved_images,
        stem=f"{source.stem} (караоке)",
        original=source if include_vocals else None,
    )


def _finalize_song(
    prepared: _PreparedSong, work: Path, output: Path, output_format: str, progress: Progress,
) -> Path:
    return _export(
        prepared.project, prepared.instrumental, prepared.images, work, output,
        prepared.stem, output_format, progress, new=True, original=prepared.original,
    )


def convert(source: Path, output: Path, lyrics: Path | None, images: list[Path],
            language: str, model: str, progress: Progress, *, label_language: str | None = None,
            output_format: str = "mp4", include_vocals: bool = False) -> Path:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    device = _device()
    with _workspace(output) as work:
        prepared = _prepare_song(
            source, work, lyrics, images, language, model, device, progress,
            label_language=label_language, include_vocals=include_vocals,
        )
        return _finalize_song(prepared, work, output, output_format, progress)


def convert_batch(
    items: list[BatchItem],
    on_progress: Callable[[int, int, str], None],
    on_done: Callable[[int, Path | None, str], None],
    *,
    is_cancelled: Callable[[], bool] | None = None,
    device: str | None = None,
) -> list[tuple[Path | None, str]]:
    """Convert multiple songs.

    On CPU-only machines this stays strictly sequential so AI inference and
    FFmpeg rendering do not contend for the same cores. When a GPU is active,
    AI inference runs on the GPU lane while the previous song exports/renders
    concurrently on the CPU/VCN lane.
    """
    if not items:
        return []
    active_device = _device() if device is None else device
    results: list[tuple[Path | None, str]] = [(None, "")] * len(items)
    stop = threading.Event()
    callback_lock = threading.Lock()

    def cancelled() -> bool:
        if stop.is_set():
            return True
        if is_cancelled is not None and is_cancelled():
            stop.set()
            return True
        return False

    def track_progress(index: int) -> Progress:
        def emit(percent: int, message: str):
            if cancelled():
                raise KeyboardInterrupt
            with callback_lock:
                on_progress(index, percent, message)
        return emit

    def report_done(index: int, result: Path | None, error: str):
        results[index] = (result, error)
        with callback_lock:
            on_done(index, result, error)

    # CPU-only mode or single item: keep a single sequential pipeline.
    if active_device == "cpu" or len(items) <= 1:
        for index, item in enumerate(items):
            if cancelled():
                raise KeyboardInterrupt
            try:
                output = item.output.resolve()
                with _workspace(output) as work:
                    prepared = _prepare_song(
                        item.source, work, item.lyrics, item.images, item.language,
                        item.model, active_device, track_progress(index),
                        label_language=item.label_language,
                        include_vocals=item.include_vocals,
                    )
                    result = _finalize_song(
                        prepared, work, output, item.output_format, track_progress(index),
                    )
            except KeyboardInterrupt:
                stop.set()
                raise
            except Exception as exc:
                report_done(index, None, str(exc) or type(exc).__name__)
            else:
                report_done(index, result, "")
        return results

    # GPU mode with 2+ items: overlap GPU AI lane with CPU/VCN export lane.
    handoff: queue.Queue[_StagedJob | None] = queue.Queue(maxsize=1)
    export_failure: BaseException | None = None

    def export_jobs():
        while True:
            job = handoff.get()
            if job is None:
                return
            try:
                if cancelled():
                    return
                result = _finalize_song(
                    job.prepared, job.work, job.item.output.resolve(),
                    job.item.output_format, track_progress(job.index),
                )
            except Exception as exc:
                report_done(job.index, None, str(exc) or type(exc).__name__)
            else:
                report_done(job.index, result, "")
            finally:
                shutil.rmtree(job.work, ignore_errors=True)

    def export_worker():
        nonlocal export_failure
        try:
            export_jobs()
        except BaseException as exc:
            # A broken progress pipe can end the consumer while the producer
            # is waiting for a slot. Wake it and propagate the failure on join.
            export_failure = exc
            stop.set()

    def drain_handoff():
        while True:
            try:
                leftover = handoff.get_nowait()
            except queue.Empty:
                return
            if leftover is not None:
                shutil.rmtree(leftover.work, ignore_errors=True)

    exporter = threading.Thread(target=export_worker, name="karaoke-export", daemon=True)
    exporter.start()
    interrupted = False
    try:
        for index, item in enumerate(items):
            if cancelled():
                interrupted = True
                break
            work = None
            transferred = False
            try:
                work = _make_workspace(item.output.resolve())
                prepared = _prepare_song(
                    item.source, work, item.lyrics, item.images, item.language,
                    item.model, active_device, track_progress(index),
                    label_language=item.label_language,
                    include_vocals=item.include_vocals,
                )
                staged = _StagedJob(index, item, work, prepared)
                while True:
                    if cancelled():
                        interrupted = True
                        raise KeyboardInterrupt
                    try:
                        handoff.put(staged, timeout=0.1)
                        transferred = True
                        break
                    except queue.Full:
                        continue
            except KeyboardInterrupt:
                interrupted = True
                stop.set()
                break
            except Exception as exc:
                report_done(index, None, str(exc) or type(exc).__name__)
            finally:
                if work is not None and not transferred:
                    shutil.rmtree(work, ignore_errors=True)
    except BaseException:
        stop.set()
        raise
    finally:
        if interrupted or cancelled():
            stop.set()
            drain_handoff()
        while exporter.is_alive():
            if cancelled():
                stop.set()
            try:
                handoff.put(None, timeout=0.1)
                break
            except queue.Full:
                if stop.is_set():
                    drain_handoff()
        while exporter.is_alive():
            if cancelled():
                stop.set()
            exporter.join(timeout=0.1)
        # A queued job may have arrived just as the exporter stopped.
        drain_handoff()

    if export_failure is not None:
        raise export_failure
    if interrupted or stop.is_set():
        raise KeyboardInterrupt
    return results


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
