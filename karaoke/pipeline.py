"""Conversion and re-rendering. Only publish completed results."""

from collections.abc import Callable, Iterable, Iterator, Mapping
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
from .alignment import align, read_lyrics_document
from .audio import (
    RATE, decode, extract_cover, mono16, parse_metadata_fields, parse_vocal_tracks,
    read_tags, resolve_mp4_metadata, save_wav,
)
from .backgrounds import slideshow
from .package import MAX_SLIDES, pack
from .recognition import recognize
from .render import extract_poster, render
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
    poster_suffix: str | None = None
    metadata_fields: tuple[str, ...] | None = None
    metadata: dict[str, str] | None = None
    background_mode: str = "default"
    vocal_tracks: tuple[float, ...] = ()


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
    poster_file: Path | None = None
    poster_suffix: str | None = None


@dataclass(frozen=True)
class _PublishJob:
    index: int
    work: Path
    artifacts: list[_BuiltArtifact]


_COPY_CHUNK = 4 * 1024 * 1024
_BAD_POSTER_CHARS = set('/\\:*?"<>|\r\n\0')
BACKGROUND_MODES = ("default", "cover")


def _validate_poster_suffix(suffix: str | None) -> str | None:
    if suffix is None:
        return None
    if not isinstance(suffix, str) or ".." in suffix or any(ch in _BAD_POSTER_CHARS for ch in suffix):
        raise ValueError("Недопустимый суффикс имени файла для постера.")
    return suffix


def _validate_background_mode(mode: str | None) -> str:
    if mode is None:
        return "default"
    normalized = str(mode).strip().lower()
    if normalized not in BACKGROUND_MODES:
        supported = ", ".join(BACKGROUND_MODES)
        raise ValueError(f"Неизвестный режим фона «{mode}». Доступные: {supported}.")
    return normalized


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


def _copy_file_buffered(src: Path, dst: Path) -> None:
    with src.open("rb") as reader, dst.open("wb") as writer:
        shutil.copyfileobj(reader, writer, _COPY_CHUNK)


def _stage_inputs(item: BatchItem, work: Path) -> tuple[Path, Path | None]:
    """Copy source audio and optional lyrics once into the local staging workspace."""
    staged_dir = work / "input"
    staged_dir.mkdir()
    src = item.source.resolve(strict=True)
    staged_source = staged_dir / src.name
    _copy_file_buffered(src, staged_source)
    staged_lyrics = None
    if item.lyrics is not None:
        lyr = item.lyrics.resolve(strict=True)
        staged_lyrics = staged_dir / lyr.name
        if staged_lyrics == staged_source:
            staged_lyrics = staged_dir / f"lyrics{lyr.suffix}"
        _copy_file_buffered(lyr, staged_lyrics)
    return staged_source, staged_lyrics


def _copy_file_atomic(src: Path, dst: Path) -> None:
    """Stream-copy to a hidden sibling file and replace atomically so destination ACLs apply."""
    part = dst.parent / f".karaoke-pub-{uuid4().hex}.part"
    try:
        _copy_file_buffered(src, part)
        part.replace(dst)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _copy_dir_atomic(src: Path, dst: Path) -> None:
    part = dst.parent / f".karaoke-pub-{uuid4().hex}.part"
    try:
        part.mkdir(mode=0o755)
        for entry in src.iterdir():
            if entry.is_file():
                with entry.open("rb") as reader, (part / entry.name).open("wb") as writer:
                    shutil.copyfileobj(reader, writer, _COPY_CHUNK)
        part.replace(dst)
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)
        raise


def _publish_artifact(artifact: _BuiltArtifact, work: Path) -> Path:
    output = artifact.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    save_project = artifact.project_dir is not None
    has_poster = artifact.poster_file is not None and artifact.poster_suffix is not None
    version = 1
    while True:
        name = artifact.stem if version == 1 else f"{artifact.stem} ({version})"
        result = output / f"{name}.{artifact.output_format}"
        folder = output / f"{name}.karaoke"
        poster = (output / f"{name}{artifact.poster_suffix}.jpg") if has_poster else None
        if (
            not result.exists()
            and (not save_project or not folder.exists())
            and (poster is None or not poster.exists())
        ):
            break
        version += 1
    same_parent = work.parent.resolve() == output
    if save_project:
        if same_parent:
            artifact.project_dir.rename(folder)
        else:
            _copy_dir_atomic(artifact.project_dir, folder)
    if same_parent:
        artifact.src_file.rename(result)
    else:
        _copy_file_atomic(artifact.src_file, result)
    if has_poster and poster is not None:
        if same_parent:
            artifact.poster_file.rename(poster)
        else:
            _copy_file_atomic(artifact.poster_file, poster)
    return result


def _publish(
    temp: Path, output: Path, stem: str, save_project: bool, output_format="mp4",
    *, poster_file: Path | None = None, poster_suffix: str | None = None,
) -> Path:
    artifact = _BuiltArtifact(
        src_file=temp / f"video.{output_format}",
        project_dir=(temp / "project") if save_project else None,
        output_dir=output,
        stem=stem,
        output_format=output_format,
        poster_file=poster_file,
        poster_suffix=poster_suffix,
    )
    return _publish_artifact(artifact, temp)


def _build_outputs(
    prepared: _PreparedSong, work: Path, item: BatchItem, progress: Progress,
) -> list[_BuiltArtifact]:
    targets = [(item.output_format, item.output), *item.extra_outputs]
    poster_suffix = _validate_poster_suffix(item.poster_suffix)
    vocal_tracks = parse_vocal_tracks(item.vocal_tracks)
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
        extra_kwargs = {}
        if fmt == "kyo" and prepared.original:
            extra_kwargs["original"] = prepared.original
        elif fmt == "mp4" and vocal_tracks:
            extra_kwargs["original"] = prepared.original
            extra_kwargs["vocal_tracks"] = vocal_tracks
        build(
            prepared.project, prepared.instrumental, prepared.images, out_file, stage_work,
            lambda p, s=span_start, e=span_end, m=message: progress(s + int(p * (e - s)), m),
            **extra_kwargs,
        )
        poster_file = (
            extract_poster(out_file, stage_work / "poster.jpg")
            if fmt == "mp4" and poster_suffix is not None else None
        )
        artifacts.append(_BuiltArtifact(
            src_file=out_file,
            project_dir=(work / "project") if save_project else None,
            output_dir=dest,
            stem=prepared.stem,
            output_format=fmt,
            poster_file=poster_file,
            poster_suffix=poster_suffix if poster_file is not None else None,
        ))
        done_weight += weight
    return artifacts


def _publish_artifacts(artifacts: list[_BuiltArtifact], work: Path, progress: Progress) -> Path:
    progress(99, "Сохраняю файлы")
    published = [_publish_artifact(artifact, work) for artifact in artifacts]
    return published[0]


def _export(
    project, instrumental, images, work, output, stem, output_format, progress,
    *, new, original=None, poster_suffix: str | None = None,
    vocal_tracks: tuple[float, ...] = (),
):
    poster_suffix = _validate_poster_suffix(poster_suffix)
    tracks = parse_vocal_tracks(vocal_tracks)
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
    out_file = work / f"video.{output_format}"
    extra_kwargs = {}
    if output_format == "kyo" and original:
        extra_kwargs["original"] = original
    elif output_format == "mp4" and tracks:
        extra_kwargs["original"] = original
        extra_kwargs["vocal_tracks"] = tracks
    build(project, instrumental, images, out_file, work,
          lambda p: progress(start + int(p * (99 - start)), message),
          **extra_kwargs)
    poster_file = (
        extract_poster(out_file, work / "poster.jpg")
        if output_format == "mp4" and poster_suffix is not None else None
    )
    progress(99, "Сохраняю файлы")
    return _publish(
        work, output, stem, new and output_format == "mp4", output_format,
        poster_file=poster_file,
        poster_suffix=poster_suffix if poster_file is not None else None,
    )


def _prepare_song(
    source: Path, work: Path, lyrics: Path | None, images: list[Path],
    language: str, model: str, device: str, progress: Progress, *,
    label_language: str | None = None, include_vocals: bool = False,
    metadata_fields: Iterable[str] | str | None = None,
    metadata_overrides: Mapping[str, str] | None = None,
    background_mode: str = "default",
) -> _PreparedSong:
    if label_language is None:
        label_language = i18n.load_label_language()
    fields = parse_metadata_fields(metadata_fields)
    mode = _validate_background_mode(background_mode)
    progress(0, "Проверяю файлы")
    source = source.resolve(strict=True)
    supplied_doc = read_lyrics_document(lyrics) if lyrics else None
    supplied = supplied_doc.lyrics if supplied_doc else None
    timed_lines = supplied_doc.timed_lines if supplied_doc else None
    project_dir = work / "project"
    project_dir.mkdir()
    instrumental = project_dir / "instrumental.wav"
    source_tags = read_tags(source)
    overrides = {
        str(k).strip().lower(): str(v).strip()
        for k, v in (metadata_overrides or {}).items()
        if v is not None and str(v).strip()
    }
    title = overrides.get("title") or source_tags.get("title") or source.stem
    artist = overrides.get("artist") or source_tags.get("artist", "")
    mp4_metadata = resolve_mp4_metadata(source_tags, fields, overrides)
    mix = decode(source)
    duration = round(mix.shape[1] * 1000 / RATE)
    if duration < 500:
        raise ValueError("Запись слишком короткая для песни.")
    if mode == "cover":
        cover = extract_cover(source, project_dir / "cover.png")
        if cover is not None:
            resolved_images = _job_images([cover], duration)
            project_images = [cover.name]
        elif images:
            resolved_images = _job_images(images, duration)
            project_images = list(map(str, resolved_images))
        else:
            resolved_images = []
            project_images = []
    else:
        resolved_images = _job_images(images, duration)
        project_images = list(map(str, resolved_images))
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
    project = Project(
        title, artist, duration, words, project_images,
        label_language, metadata=mp4_metadata,
    )
    return _PreparedSong(
        project=project,
        instrumental=instrumental,
        images=resolved_images,
        stem=f"{source.stem} (караоке)",
        original=source if include_vocals else None,
    )


def _finalize_song(
    prepared: _PreparedSong, work: Path, output: Path, output_format: str, progress: Progress,
    *, poster_suffix: str | None = None, vocal_tracks: tuple[float, ...] = (),
) -> Path:
    return _export(
        prepared.project, prepared.instrumental, prepared.images, work, output,
        prepared.stem, output_format, progress, new=True, original=prepared.original,
        poster_suffix=poster_suffix, vocal_tracks=vocal_tracks,
    )


def convert(source: Path, output: Path, lyrics: Path | None, images: list[Path],
            language: str, model: str, progress: Progress, *, label_language: str | None = None,
            output_format: str = "mp4", include_vocals: bool = False,
            poster_suffix: str | None = None,
            metadata_fields: Iterable[str] | str | None = None,
            metadata_overrides: Mapping[str, str] | None = None,
            background_mode: str = "default",
            vocal_tracks: str | bool | Iterable[float | int] | None = None) -> Path:
    _validate_poster_suffix(poster_suffix)
    fields = parse_metadata_fields(metadata_fields)
    mode = _validate_background_mode(background_mode)
    tracks = parse_vocal_tracks(vocal_tracks)
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    device = _device()
    with _workspace(output) as work:
        prepared = _prepare_song(
            source, work, lyrics, images, language, model, device, progress,
            label_language=label_language, include_vocals=bool(include_vocals or tracks),
            metadata_fields=fields, metadata_overrides=metadata_overrides,
            background_mode=mode,
        )
        return _finalize_song(
            prepared, work, output, output_format, progress,
            poster_suffix=poster_suffix, vocal_tracks=tracks,
        )


def convert_batch(
    items: list[BatchItem],
    on_progress: Callable[[int, int, str], None],
    on_done: Callable[[int, Path | None, str], None],
    *,
    is_cancelled: Callable[[], bool] | None = None,
    device: str | None = None,
    staging_dir: Path | None = None,
) -> list[tuple[Path | None, str]]:
    """Convert multiple songs.

    On CPU-only machines this stays strictly sequential so AI inference and
    FFmpeg rendering do not contend for the same cores. When a GPU is active,
    AI inference runs on the GPU lane while the previous song exports/renders
    concurrently on the CPU/VCN lane. When ``staging_dir`` is provided, a third
    asynchronous publishing lane copies finished artifacts from ``staging_dir``
    to their target directories so slow HDD or network storage never stalls
    the GPU or CPU lanes.
    """
    if not items:
        return []
    for item in items:
        _validate_poster_suffix(item.poster_suffix)
        parse_metadata_fields(item.metadata_fields)
        _validate_background_mode(item.background_mode)
        parse_vocal_tracks(item.vocal_tracks)
    active_device = _device() if device is None else device
    staging_root = staging_dir.resolve() if staging_dir is not None else None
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

    def finalize_direct(index: int, item: BatchItem, work: Path, prepared: _PreparedSong) -> Path:
        progress = track_progress(index)
        if (not item.extra_outputs and staging_root is None
                and item.poster_suffix is None and not item.vocal_tracks):
            return _finalize_song(prepared, work, item.output.resolve(), item.output_format, progress)
        artifacts = _build_outputs(prepared, work, item, progress)
        return _publish_artifacts(artifacts, work, progress)

    # CPU-only mode or single item: keep a single sequential pipeline.
    if active_device == "cpu" or len(items) <= 1:
        for index, item in enumerate(items):
            if cancelled():
                raise KeyboardInterrupt
            workspace_parent = staging_root or item.output.resolve()
            try:
                with _workspace(workspace_parent) as work:
                    source, lyrics = (
                        _stage_inputs(item, work) if staging_root is not None
                        else (item.source, item.lyrics)
                    )
                    prepared = _prepare_song(
                        source, work, lyrics, item.images, item.language,
                        item.model, active_device, track_progress(index),
                        label_language=item.label_language,
                        include_vocals=bool(item.include_vocals or item.vocal_tracks),
                        metadata_fields=item.metadata_fields,
                        metadata_overrides=item.metadata,
                        background_mode=item.background_mode,
                    )
                    result = finalize_direct(index, item, work, prepared)
                report_done(index, result, "")
            except KeyboardInterrupt:
                stop.set()
                raise
            except Exception as exc:
                report_done(index, None, str(exc) or type(exc).__name__)
        return results

    # GPU mode with 2+ items: overlap GPU AI lane with CPU/VCN export lane,
    # and add asynchronous prefetch + publishing lanes when staging_dir is configured.
    prefetch_queue: queue.Queue[_PrefetchedJob | None] | None = (
        queue.Queue(maxsize=1) if staging_root is not None else None
    )
    handoff: queue.Queue[_StagedJob | None] = queue.Queue(maxsize=1)
    publish_queue: queue.Queue[_PublishJob | None] | None = (
        queue.Queue(maxsize=2) if staging_root is not None else None
    )
    prefetch_cancelled = False
    export_cancelled = False
    publish_cancelled = False

    def drain_queue(q):
        while True:
            try:
                leftover = q.get_nowait()
            except queue.Empty:
                return
            if leftover is not None:
                shutil.rmtree(leftover.work, ignore_errors=True)

    def prefetch_worker():
        nonlocal prefetch_cancelled
        assert prefetch_queue is not None and staging_root is not None
        try:
            for index, item in enumerate(items):
                if cancelled():
                    prefetch_cancelled = True
                    return
                work = _make_workspace(staging_root)
                transferred = False
                try:
                    source, lyrics = _stage_inputs(item, work)
                    prefetched = _PrefetchedJob(index, item, work, source, lyrics)
                    while True:
                        if cancelled():
                            prefetch_cancelled = True
                            return
                        try:
                            prefetch_queue.put(prefetched, timeout=0.1)
                            transferred = True
                            break
                        except queue.Full:
                            continue
                except KeyboardInterrupt:
                    prefetch_cancelled = True
                    stop.set()
                    return
                except Exception as exc:
                    report_done(index, None, str(exc) or type(exc).__name__)
                finally:
                    if not transferred:
                        shutil.rmtree(work, ignore_errors=True)
        finally:
            while True:
                try:
                    prefetch_queue.put(None, timeout=0.1)
                    return
                except queue.Full:
                    if stop.is_set():
                        drain_queue(prefetch_queue)

    def publish_worker():
        nonlocal publish_cancelled
        assert publish_queue is not None
        while True:
            job = publish_queue.get()
            if job is None:
                return
            try:
                if cancelled():
                    publish_cancelled = True
                    return
                result = _publish_artifacts(job.artifacts, job.work, track_progress(job.index))
                report_done(job.index, result, "")
            except KeyboardInterrupt:
                publish_cancelled = True
                stop.set()
                return
            except Exception as exc:
                report_done(job.index, None, str(exc) or type(exc).__name__)
            finally:
                shutil.rmtree(job.work, ignore_errors=True)

    def export_worker():
        nonlocal export_cancelled
        while True:
            job = handoff.get()
            if job is None:
                return
            transferred_to_publish = False
            try:
                if cancelled():
                    export_cancelled = True
                    return
                if publish_queue is not None:
                    artifacts = _build_outputs(
                        job.prepared, job.work, job.item, track_progress(job.index),
                    )
                    pub_job = _PublishJob(job.index, job.work, artifacts)
                    while True:
                        if cancelled():
                            export_cancelled = True
                            raise KeyboardInterrupt
                        try:
                            publish_queue.put(pub_job, timeout=0.1)
                            transferred_to_publish = True
                            break
                        except queue.Full:
                            continue
                else:
                    result = finalize_direct(job.index, job.item, job.work, job.prepared)
                    report_done(job.index, result, "")
            except KeyboardInterrupt:
                export_cancelled = True
                stop.set()
                return
            except Exception as exc:
                report_done(job.index, None, str(exc) or type(exc).__name__)
            finally:
                if not transferred_to_publish:
                    shutil.rmtree(job.work, ignore_errors=True)

    prefetcher = (
        threading.Thread(target=prefetch_worker, name="karaoke-prefetch", daemon=True)
        if prefetch_queue is not None else None
    )
    publisher = (
        threading.Thread(target=publish_worker, name="karaoke-publish", daemon=True)
        if publish_queue is not None else None
    )
    if prefetcher is not None:
        prefetcher.start()
    if publisher is not None:
        publisher.start()
    exporter = threading.Thread(target=export_worker, name="karaoke-export", daemon=True)
    exporter.start()
    interrupted = False
    try:
        if prefetch_queue is not None:
            while True:
                if cancelled():
                    interrupted = True
                    break
                try:
                    prefetched = prefetch_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if prefetched is None:
                    break
                index, item, work = prefetched.index, prefetched.item, prefetched.work
                transferred = False
                try:
                    prepared = _prepare_song(
                        prefetched.source, work, prefetched.lyrics, item.images, item.language,
                        item.model, active_device, track_progress(index),
                        label_language=item.label_language,
                        include_vocals=bool(item.include_vocals or item.vocal_tracks),
                        metadata_fields=item.metadata_fields,
                        metadata_overrides=item.metadata,
                        background_mode=item.background_mode,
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
                    if not transferred:
                        shutil.rmtree(work, ignore_errors=True)
        else:
            for index, item in enumerate(items):
                if cancelled():
                    interrupted = True
                    break
                work = _make_workspace(item.output.resolve())
                transferred = False
                try:
                    prepared = _prepare_song(
                        item.source, work, item.lyrics, item.images, item.language,
                        item.model, active_device, track_progress(index),
                        label_language=item.label_language,
                        include_vocals=bool(item.include_vocals or item.vocal_tracks),
                        metadata_fields=item.metadata_fields,
                        metadata_overrides=item.metadata,
                        background_mode=item.background_mode,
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
                    if not transferred:
                        shutil.rmtree(work, ignore_errors=True)
    finally:
        if interrupted or cancelled():
            stop.set()
        if prefetch_queue is not None and prefetcher is not None:
            if stop.is_set():
                drain_queue(prefetch_queue)
            while prefetcher.is_alive():
                if stop.is_set():
                    drain_queue(prefetch_queue)
                prefetcher.join(timeout=0.1)
            drain_queue(prefetch_queue)
        if stop.is_set():
            drain_queue(handoff)
        while exporter.is_alive():
            if cancelled():
                stop.set()
            try:
                handoff.put(None, timeout=0.1)
                break
            except queue.Full:
                if stop.is_set():
                    drain_queue(handoff)
        while exporter.is_alive():
            if cancelled():
                stop.set()
            exporter.join(timeout=0.1)
        if publish_queue is not None and publisher is not None:
            if interrupted or export_cancelled or stop.is_set():
                stop.set()
                drain_queue(publish_queue)
            while publisher.is_alive():
                if cancelled():
                    stop.set()
                try:
                    publish_queue.put(None, timeout=0.1)
                    break
                except queue.Full:
                    if stop.is_set():
                        drain_queue(publish_queue)
            while publisher.is_alive():
                if cancelled():
                    stop.set()
                publisher.join(timeout=0.1)

    if interrupted or prefetch_cancelled or export_cancelled or publish_cancelled or stop.is_set():
        raise KeyboardInterrupt
    return results


def rerender(path: Path, output: Path | None, images: list[Path] | None, progress: Progress,
             *, label_language: str | None = None, output_format: str = "mp4",
             original: Path | None = None, poster_suffix: str | None = None,
             metadata_fields: Iterable[str] | str | None = None,
             metadata_overrides: Mapping[str, str] | None = None,
             vocal_tracks: str | bool | Iterable[float | int] | None = None) -> Path:
    _validate_poster_suffix(poster_suffix)
    fields = parse_metadata_fields(metadata_fields)
    tracks = parse_vocal_tracks(vocal_tracks)
    if output_format == "mp4" and tracks and original is None:
        raise ValueError("Для добавления вокальных дорожек в MP4 укажите --original.")
    path = path.resolve(strict=True)
    if path.is_dir():
        path = path / "project.json"
    project = Project.load(path)
    overrides = {
        str(k).strip().lower(): str(v).strip()
        for k, v in (metadata_overrides or {}).items()
        if v is not None and str(v).strip()
    }
    base_tags = {**project.metadata, "title": project.title}
    if project.artist:
        base_tags["artist"] = project.artist
    mp4_metadata = resolve_mp4_metadata(base_tags, fields, overrides)
    project = replace(
        project,
        title=overrides.get("title") or project.title,
        artist=overrides.get("artist") or project.artist,
        label_language=project.label_language if label_language is None else label_language,
        metadata=mp4_metadata,
    )
    output = (output or path.parent.parent).resolve()
    output.mkdir(parents=True, exist_ok=True)
    saved_images = [
        (path.parent / p if not Path(p).is_absolute() else Path(p))
        for p in project.images
    ]
    pictures = _job_images(saved_images if images is None else images, project.duration_ms)
    instrumental = (path.parent / "instrumental.wav").resolve(strict=True)
    with _workspace(output) as work:
        return _export(project, instrumental, pictures, work, output, path.parent.stem,
                       output_format, progress, new=False, original=original,
                       poster_suffix=poster_suffix, vocal_tracks=tracks)
