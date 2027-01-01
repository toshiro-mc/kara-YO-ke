"""Conversion and re-rendering. Only publish completed results."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
import gc
import os
from pathlib import Path
import queue
import shutil
import threading
from uuid import uuid4
import warnings

from . import i18n, models
from .alignment import align, read_lyrics_document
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
    extra_outputs: tuple[tuple[str, Path], ...] = ()


@dataclass(frozen=True)
class _PreparedSong:
    project: Project
    instrumental: Path
    images: list[Path]
    stem: str
    original: Path | None


@dataclass(frozen=True)
class _PrefetchedJob:
    index: int
    item: BatchItem
    work: Path
    source: Path
    lyrics: Path | None


@dataclass(frozen=True)
class _StagedJob:
    index: int
    item: BatchItem
    work: Path
    prepared: _PreparedSong


@dataclass(frozen=True)
class _BuiltArtifact:
    src_file: Path
    project_dir: Path | None
    output_dir: Path
    stem: str
    output_format: str


@dataclass(frozen=True)
class _PublishJob:
    index: int
    work: Path
    artifacts: list[_BuiltArtifact]


_COPY_CHUNK = 4 * 1024 * 1024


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


def _copy_file_buffered(src: Path, dst: Path, check_cancel: Callable[[], None] | None = None) -> None:
    with src.open("rb") as reader, dst.open("xb") as writer:
        while True:
            if check_cancel is not None:
                check_cancel()
            chunk = reader.read(_COPY_CHUNK)
            if not chunk:
                break
            writer.write(chunk)


def _stage_inputs(item: BatchItem, work: Path, check_cancel: Callable[[], None]) -> tuple[Path, Path | None]:
    """Copy source audio and optional lyrics once into the local staging workspace."""
    staged_dir = work / "input"
    staged_dir.mkdir()
    src = item.source.resolve(strict=True)
    staged_source = staged_dir / src.name
    _copy_file_buffered(src, staged_source, check_cancel)
    staged_lyrics = None
    if item.lyrics is not None:
        lyr = item.lyrics.resolve(strict=True)
        staged_lyrics = staged_dir / lyr.name
        if staged_lyrics == staged_source:
            staged_lyrics = staged_dir / f"lyrics-{lyr.name}"
        _copy_file_buffered(lyr, staged_lyrics, check_cancel)
    return staged_source, staged_lyrics


def _install_file(src: Path, dst: Path, created: list[tuple[Path, os.stat_result]]) -> None:
    # Another writer may claim the name while we copy across the network.
    # Windows rename fails on collision. POSIX rename would replace the file.
    identity = src.lstat()
    if os.name == "nt":
        src.rename(dst)
    else:
        os.link(src, dst)
    created.append((dst, identity))
    if os.name != "nt":
        src.unlink()


def _rollback_publication(created: list[tuple[Path, os.stat_result]]) -> None:
    for path, before in reversed(created):
        try:
            now = path.lstat()
            if not before.st_ino or not os.path.samestat(before, now):
                continue
            if path.is_dir():
                path.rmdir()  # Never recursively remove a published project.
            elif (before.st_size, before.st_mtime_ns) == (now.st_size, now.st_mtime_ns):
                path.unlink()
        except OSError:
            # Preserve the original failure if a share went offline or a user added files.
            pass


def _publication_paths(artifacts: list[_BuiltArtifact]) -> list[Path]:
    # Both formats from the same song should carry the same collision suffix.
    names = [(a.output_dir.resolve(), a.stem, a.output_format) for a in artifacts]
    if len(set(names)) != len(names):
        raise ValueError("Повторяется формат и папка назначения для одной песни.")
    version = 1
    while True:
        suffix = "" if version == 1 else f" ({version})"
        paths = [folder / f"{stem}{suffix}.{fmt}" for folder, stem, fmt in names]
        # Even a standalone MP4 can pick up an unrelated project's backing track.
        if not any(os.path.lexists(p) or (p.suffix == ".mp4" and os.path.lexists(p.with_suffix(".karaoke")))
                   for p in paths):
            return paths
        version += 1


def _publish(temp: Path, output: Path, stem: str, save_project: bool, output_format="mp4") -> Path:
    artifact = _BuiltArtifact(
        src_file=temp / f"video.{output_format}",
        project_dir=(temp / "project") if save_project else None,
        output_dir=output,
        stem=stem,
        output_format=output_format,
    )
    return _publish_artifacts([artifact], temp, lambda *_: None)


def _build_outputs(
    prepared: _PreparedSong, work: Path, item: BatchItem, progress: Progress,
) -> list[_BuiltArtifact]:
    targets = [(item.output_format, item.output), *item.extra_outputs]
    has_kyo = any(fmt == "kyo" for fmt, _ in targets)
    weights = [3 if fmt == "kyo" else 7 for fmt, _ in targets]
    total_weight = sum(weights)
    artifacts: list[_BuiltArtifact] = []
    done_weight = 0
    for idx, ((fmt, dest), weight) in enumerate(zip(targets, weights)):
        stage_work = work / f"export_{idx}"
        stage_work.mkdir()
        out_file = stage_work / f"video.{fmt}"
        save_project = fmt == "mp4" and idx == 0 and not has_kyo
        if fmt == "kyo":
            build, message = pack, "Упаковываю караоке"
        elif fmt == "mp4":
            build, message = render, "Создаю видео"
            if save_project:
                prepared.project.save(work / "project" / "project.json")
        else:
            raise ValueError("Неизвестный формат караоке.")
        span_start = 55 + int(43 * done_weight / total_weight)
        span_end = 55 + int(43 * (done_weight + weight) / total_weight)
        build(
            prepared.project, prepared.instrumental, prepared.images, out_file, stage_work,
            lambda p, s=span_start, e=span_end, m=message: progress(s + int(p * (e - s)), m),
            **({"original": prepared.original} if prepared.original and fmt == "kyo" else {}),
        )
        artifacts.append(_BuiltArtifact(
            src_file=out_file,
            project_dir=(work / "project") if save_project else None,
            output_dir=dest,
            stem=prepared.stem,
            output_format=fmt,
        ))
        done_weight += weight
    return artifacts


def _publish_artifacts(artifacts: list[_BuiltArtifact], work: Path, progress: Progress) -> Path:
    def check_cancel():
        progress(99, "Сохраняю файлы")

    check_cancel()
    paths = _publication_paths(artifacts)
    standalone = {p for a, p in zip(artifacts, paths) if a.output_format == "mp4" and a.project_dir is None}
    temporary = []
    created = []
    pending = []
    try:
        # Complete every slow copy before exposing the first result. Each private
        # staging folder inherits its destination's ACL and stays on that volume.
        for artifact, path in zip(artifacts, paths):
            output = path.parent
            output.mkdir(parents=True, exist_ok=True)
            files = []
            if artifact.project_dir is not None:
                folder = path.with_suffix(".karaoke")
                pending.append((None, folder))
                files.extend((src, folder / src.name) for src in artifact.project_dir.iterdir() if src.is_file())
            files.append((artifact.src_file, path))
            if output == work.parent.resolve():
                pending.extend(files)
                continue
            part = output / f".karaoke-pub-{uuid4().hex}.part"
            part.mkdir(mode=0o755)
            temporary.append(part)
            for src, dst in files:
                local = part / src.name
                _copy_file_buffered(src, local, check_cancel)
                pending.append((local, dst))

        for src, dst in pending:
            check_cancel()
            if dst in standalone and os.path.lexists(dst.with_suffix(".karaoke")):
                raise FileExistsError(f"Имя занято проектом: {dst.with_suffix('.karaoke')}")
            if src is None:
                dst.mkdir(mode=0o755)
                created.append((dst, dst.lstat()))
            else:
                _install_file(src, dst, created)
        return paths[0]
    except BaseException:
        _rollback_publication(created)
        raise
    finally:
        for part in temporary:
            shutil.rmtree(part, ignore_errors=True)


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
    supplied_doc = read_lyrics_document(lyrics) if lyrics else None
    supplied = supplied_doc.lyrics if supplied_doc else None
    timed_lines = supplied_doc.timed_lines if supplied_doc else None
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
        lambda gpu, notify: align(
            voice, sections, language, gpu, duration, notify, timed_lines=timed_lines,
        ),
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
    staging_dir: Path | None = None,
) -> list[tuple[Path | None, str]]:
    """Convert songs sequentially on CPU, or overlap inference and export on GPU.

    A staging directory adds bounded prefetch and publish queues for slow disks.
    Each job owns its workspace until the next queue accepts it.
    """
    if not items:
        return []
    active_device = _device() if device is None else device
    staging_root = staging_dir.resolve() if staging_dir is not None else None
    results: list[tuple[Path | None, str]] = [(None, "")] * len(items)
    stop = threading.Event()
    callback_lock = threading.Lock()

    def check_cancel():
        if stop.is_set() or (is_cancelled is not None and is_cancelled()):
            stop.set()
            raise KeyboardInterrupt

    def track_progress(index: int) -> Progress:
        def emit(percent: int, message: str):
            check_cancel()
            with callback_lock:
                on_progress(index, percent, message)
        return emit

    def report_done(index: int, result: Path | None, error: str):
        results[index] = (result, error)
        with callback_lock:
            on_done(index, result, error)

    def inputs() -> Iterator[_PrefetchedJob]:
        for index, item in enumerate(items):
            check_cancel()
            work = None
            try:
                work = _make_workspace(staging_root or item.output.resolve())
                if staging_root is not None:
                    source, lyrics = _stage_inputs(item, work, check_cancel)
                else:
                    source, lyrics = item.source, item.lyrics
            except BaseException as exc:
                if work is not None:
                    shutil.rmtree(work, ignore_errors=True)
                if not isinstance(exc, Exception):
                    raise
                report_done(index, None, str(exc) or type(exc).__name__)
            else:
                yield _PrefetchedJob(index, item, work, source, lyrics)

    def prepare(job: _PrefetchedJob) -> _StagedJob:
        item = job.item
        prepared = _prepare_song(
            job.source, job.work, job.lyrics, item.images, item.language,
            item.model, active_device, track_progress(job.index),
            label_language=item.label_language, include_vocals=item.include_vocals,
        )
        return _StagedJob(job.index, item, job.work, prepared)

    def build(job: _StagedJob) -> _PublishJob:
        artifacts = _build_outputs(job.prepared, job.work, job.item, track_progress(job.index))
        return _PublishJob(job.index, job.work, artifacts)

    def publish(job: _PublishJob) -> Path:
        return _publish_artifacts(job.artifacts, job.work, track_progress(job.index))

    def finalize_direct(job: _StagedJob) -> Path:
        if job.item.extra_outputs or staging_root is not None:
            return publish(build(job))
        return _finalize_song(
            job.prepared, job.work, job.item.output.resolve(), job.item.output_format,
            track_progress(job.index),
        )

    def send(channel, job):
        while True:
            check_cancel()
            try:
                channel.put(job, timeout=0.1)
                return
            except queue.Full:
                continue

    def receive(channel):
        while True:
            check_cancel()
            try:
                job = channel.get(timeout=0.1)
            except queue.Empty:
                continue
            if job is None:
                return
            yield job

    def run_stage(jobs, operation, destination=None):
        for job in jobs:
            transferred = False
            try:
                check_cancel()
                result = operation(job)
                if destination is not None:
                    send(destination, result)
                    transferred = True
            except Exception as exc:
                report_done(job.index, None, str(exc) or type(exc).__name__)
            else:
                # A failed callback is a queue failure, not another song error.
                if destination is None:
                    report_done(job.index, result, "")
            finally:
                if not transferred:
                    shutil.rmtree(job.work, ignore_errors=True)
        if destination is not None:
            send(destination, None)

    if active_device == "cpu" or len(items) == 1:
        run_stage(inputs(), lambda job: finalize_direct(prepare(job)))
        return results

    # Timed queue operations let every stage stop even if a neighbour exits
    # unexpectedly (e.g. when the GUI closes its result pipe).
    failures: queue.SimpleQueue[BaseException] = queue.SimpleQueue()
    threads = []
    channels = []

    def worker(*args):
        try:
            run_stage(*args)
        except KeyboardInterrupt:
            stop.set()
        except BaseException as exc:
            failures.put(exc)
            stop.set()

    def start(name, jobs, operation, destination=None):
        thread = threading.Thread(target=worker, args=(jobs, operation, destination), name=name)
        thread.start()
        threads.append(thread)

    def channel(size):
        pending = queue.Queue(maxsize=size)
        channels.append(pending)
        return pending

    try:
        handoff = channel(1)
        if staging_root is None:
            start("karaoke-export", receive(handoff), finalize_direct)
            jobs = inputs()
        else:
            prefetch, outputs = channel(1), channel(2)
            start("karaoke-prefetch", inputs(), lambda job: job, prefetch)
            start("karaoke-publish", receive(outputs), publish)
            start("karaoke-export", receive(handoff), build, outputs)
            jobs = receive(prefetch)
        run_stage(jobs, prepare, handoff)
        for thread in threads:
            while thread.is_alive():
                thread.join(timeout=0.1)
                check_cancel()
    except KeyboardInterrupt:
        stop.set()
    except BaseException:
        stop.set()
        raise
    finally:
        for thread in threads:
            thread.join()
        # Wait for the last transfer before collecting abandoned workspaces.
        for pending in channels:
            while not pending.empty():
                job = pending.get_nowait()
                if job is not None:
                    shutil.rmtree(job.work, ignore_errors=True)

    if not failures.empty():
        raise failures.get()
    if stop.is_set():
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
