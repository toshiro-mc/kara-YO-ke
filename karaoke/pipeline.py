"""Conversion and re-rendering. Only publish completed results."""

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
import gc
import os
from pathlib import Path
import platform
import queue
import shutil
import sys
import threading
from uuid import uuid4
import warnings

from . import i18n, models
from .alignment import align, read_lyrics_document
from .audio import (
    DEFAULT_METADATA_FIELDS, RATE, decode, extract_cover, mono16, parse_metadata_fields,
    parse_vocal_tracks, read_tags, resolve_mp4_metadata, save_wav,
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
    include_vocals: bool | None = None
    extra_outputs: tuple[tuple[str, Path], ...] = ()
    poster_suffix: str | None = None
    metadata_fields: tuple[str, ...] | None = None
    metadata: dict[str, str] | None = None
    background_mode: str = "default"
    vocal_tracks: tuple[float, ...] | None = None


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

    def poster_path(self, media: Path) -> Path | None:
        if self.poster_file is None or self.poster_suffix is None:
            return None
        return media.with_name(f"{media.stem}{self.poster_suffix}.jpg")


@dataclass(frozen=True)
class _PublishJob:
    index: int
    work: Path
    artifacts: list[_BuiltArtifact]


_COPY_CHUNK = 4 * 1024 * 1024
_BAD_POSTER_CHARS = set('/\\:*?"<>|')
BACKGROUND_MODES = ("default", "cover")


def _validate_poster_suffix(suffix: str | None) -> str | None:
    if suffix is None:
        return None
    if (not isinstance(suffix, str) or ".." in suffix
            or any(ord(ch) < 32 or ch in _BAD_POSTER_CHARS for ch in suffix)):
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


def _saved_fields(fields: tuple[str, ...]) -> list[str] | None:
    # Keep the default manifest compact. An empty list explicitly disables tags.
    return None if fields == DEFAULT_METADATA_FIELDS else list(fields)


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


def _radeon_arch(props):
    arch = (getattr(props, "gcnArchName", None) or "").partition(":")[0]
    if arch:
        return arch
    # Some HIP builds expose only the marketing name. Prefer the actual
    # architecture whenever it is available, even for an unfamiliar GPU.
    name = props.name.upper()
    families = {
        "gfx1201": ("RX 9070", "AI PRO R9700"),
        "gfx1200": ("RX 9060",),
        "gfx1100": ("RX 7900", "PRO W7900", "PRO W7800"),
        "gfx1101": ("RX 7800 XT", "RX 7700 XT", "PRO W7700"),
        "gfx1102": ("RX 7600", "RX 7700S", "PRO W7600"),
    }
    for arch, names in families.items():
        if any(model in name for model in names):
            return arch
    return None


def _select_radeon(cuda):
    """Choose a discrete GPU compatible with the installed ROCm device package."""
    from . import install

    target = install.rocm_arch(install.saved_state().get("variant"))
    supported = (target,) if target else install.ROCM_ARCHES
    count = cuda.device_count()
    default_available = False
    for index in range(count):
        try:
            arch = _radeon_arch(cuda.get_device_properties(index))
        except RuntimeError:
            # A broken integrated adapter need not rule out a working discrete one.
            continue
        if arch in supported:
            if count > 1:
                cuda.set_device(index)
            return True
        if index == 0:
            # Custom builds have no setup marker. Also allow a sole adapter if
            # HIP exposes no identifying information, but reject known mismatches.
            default_available = target is None or (count == 1 and arch is None)
    return default_available


def _device():
    import torch

    torch.hub.set_dir(str(models.ROOT / "hub"))
    torch.set_num_threads(min(torch.get_num_threads(), 8))
    if sys.platform == "darwin":
        if (platform.machine() == "arm64" and os.environ.get("KARAOKE_CPU") != "1"
                and torch.backends.mps.is_available()):
            return "mps"
        return "cpu"
    # PyTorch exposes HIP through the CUDA API, including fp16 autocast.
    if torch.version.hip:
        try:
            return "cuda" if torch.cuda.is_available() and _select_radeon(torch.cuda) else "cpu"
        except RuntimeError:
            return "cpu"
    return "cuda" if torch.cuda.is_available() else "cpu"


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
            # MPS and ROCm can reject individual operators at runtime.
            # NVIDIA keeps its existing out-of-memory fallback.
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
        reserved = list(paths)
        for artifact, path in zip(artifacts, paths):
            # Even a standalone MP4 can pick up an unrelated project's backing track.
            if artifact.output_format == "mp4":
                reserved.append(path.with_suffix(".karaoke"))
                poster = artifact.poster_path(path)
                if poster is not None:
                    reserved.append(poster)
        if not any(os.path.lexists(path) for path in reserved):
            return paths
        version += 1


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
    return _publish_artifacts([artifact], temp, lambda *_: None)


def _vocal_args(fmt: str, original: Path | None, tracks: tuple[float, ...] | None, *, include_kyo=True):
    if fmt == "kyo" and include_kyo and original is not None:
        return {"original": original}
    if fmt == "mp4" and tracks:
        return {"original": original, "vocal_tracks": tracks}
    return {}


def _build_outputs(
    prepared: _PreparedSong, work: Path, item: BatchItem, progress: Progress,
) -> list[_BuiltArtifact]:
    targets = [(item.output_format, item.output), *item.extra_outputs]
    poster_suffix = _validate_poster_suffix(item.poster_suffix)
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
            **_vocal_args(fmt, prepared.original, item.vocal_tracks, include_kyo=item.include_vocals),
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
            poster = artifact.poster_path(path)
            if poster is not None:
                files.append((artifact.poster_file, poster))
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


def _export(
    project, instrumental, images, work, output, stem, output_format, progress,
    *, new, original=None, poster_suffix: str | None = None,
    vocal_tracks: tuple[float, ...] = (),
):
    poster_suffix = _validate_poster_suffix(poster_suffix)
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
    build(project, instrumental, images, out_file, work,
          lambda p: progress(start + int(p * (99 - start)), message),
          **_vocal_args(output_format, original, vocal_tracks))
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
        label_language, metadata=mp4_metadata, metadata_fields=_saved_fields(fields),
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
            output_format: str = "mp4", include_vocals: bool | None = None,
            poster_suffix: str | None = None,
            metadata_fields: Iterable[str] | str | None = None,
            metadata_overrides: Mapping[str, str] | None = None,
            background_mode: str = "default",
            vocal_tracks: str | bool | Iterable[float | int] | None = None) -> Path:
    _validate_poster_suffix(poster_suffix)
    fields = parse_metadata_fields(metadata_fields)
    mode = _validate_background_mode(background_mode)
    tracks = parse_vocal_tracks(include_vocals if vocal_tracks is None else vocal_tracks)
    use_original = include_vocals if output_format == "kyo" and include_vocals is not None else bool(tracks)
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    device = _device()
    with _workspace(output) as work:
        prepared = _prepare_song(
            source, work, lyrics, images, language, model, device, progress,
            label_language=label_language, include_vocals=use_original,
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
    """Convert songs sequentially on CPU, or overlap inference and export on GPU.

    A staging directory adds bounded prefetch and publish queues for slow disks.
    Each job owns its workspace until the next queue accepts it.
    """
    if not items:
        return []
    normalized = []
    for item in items:
        _validate_poster_suffix(item.poster_suffix)
        parse_metadata_fields(item.metadata_fields)
        _validate_background_mode(item.background_mode)
        # A combined export can use the recording for MP4 while deliberately
        # omitting it from KYO. Resolve defaults before starting any AI work.
        tracks = parse_vocal_tracks(item.include_vocals if item.vocal_tracks is None else item.vocal_tracks)
        include = bool(tracks) if item.include_vocals is None else item.include_vocals
        has_mp4 = item.output_format == "mp4" or any(fmt == "mp4" for fmt, _ in item.extra_outputs)
        normalized.append(replace(item, include_vocals=include, vocal_tracks=tracks if has_mp4 else ()))
    items = normalized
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
            label_language=item.label_language, include_vocals=bool(item.include_vocals or item.vocal_tracks),
            metadata_fields=item.metadata_fields, metadata_overrides=item.metadata,
            background_mode=item.background_mode,
        )
        return _StagedJob(job.index, item, job.work, prepared)

    def build(job: _StagedJob) -> _PublishJob:
        artifacts = _build_outputs(job.prepared, job.work, job.item, track_progress(job.index))
        return _PublishJob(job.index, job.work, artifacts)

    def publish(job: _PublishJob) -> Path:
        return _publish_artifacts(job.artifacts, job.work, track_progress(job.index))

    def finalize_direct(job: _StagedJob) -> Path:
        if (job.item.extra_outputs or staging_root is not None
                or job.item.poster_suffix is not None or job.item.vocal_tracks):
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
             original: Path | None = None, poster_suffix: str | None = None,
             metadata_fields: Iterable[str] | str | None = None,
             metadata_overrides: Mapping[str, str] | None = None,
             vocal_tracks: str | bool | Iterable[float | int] | None = None) -> Path:
    _validate_poster_suffix(poster_suffix)
    tracks = parse_vocal_tracks(vocal_tracks)
    if tracks and original is None:
        raise ValueError("Для добавления вокала укажите --original.")
    path = path.resolve(strict=True)
    if path.is_dir():
        path = path / "project.json"
    project = Project.load(path)
    fields = parse_metadata_fields(project.metadata_fields if metadata_fields is None else metadata_fields)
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
        metadata=mp4_metadata, metadata_fields=_saved_fields(fields),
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
