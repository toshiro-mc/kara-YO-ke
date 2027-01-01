"""Local rendering. All paths in FFmpeg filter expressions are private ASCII names."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from .subtitles import LYRIC_PANEL, PANEL_OPACITY, Panel, make_ass, sections
from .timeline import FPS, Project


WIDTH, HEIGHT = 1920, 1080
FADE_MS = 1_200
_MIN_SEGMENT_FRAMES = FPS * 4
_MAX_WORKERS = 12
_AMF_ARGS = ("-c:v", "h264_amf", "-usage", "transcoding", "-quality", "speed",
             "-rc", "cqp", "-qp_i", "18", "-qp_p", "18")
_X264_ARGS = ("-c:v", "libx264", "-preset", "veryfast", "-crf", "18")


@lru_cache(maxsize=4)
def _select_video_encoder(ffmpeg: str) -> tuple[str, tuple[str, ...]]:
    """Prefer AMD AMF hardware H.264 when available, otherwise fall back to libx264."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        probe = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-f", "lavfi", "-i", "color=s=256x256:r=30:d=0.1", "-frames:v", "1",
                *_AMF_ARGS, "-pix_fmt", "yuv420p", "-f", "null", "-",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags, timeout=15,
        )
        if probe.returncode == 0:
            return ("h264_amf", _AMF_ARGS)
    except (OSError, subprocess.SubprocessError):
        pass
    return ("libx264", _X264_ARGS)


def _segment_bounds(total_frames: int, workers: int) -> list[tuple[int, int]]:
    base, extra = divmod(total_frames, workers)
    bounds = []
    start = 0
    for index in range(workers):
        stop = start + base + (1 if index < extra else 0)
        if stop > start:
            bounds.append((start, stop))
        start = stop
    return bounds


def _segment_count(total_frames: int) -> int:
    cpu = os.cpu_count() or 1
    return max(1, min(cpu, _MAX_WORKERS, total_frames // _MIN_SEGMENT_FRAMES))


def default_background(width: int = WIDTH, height: int = HEIGHT) -> Image.Image:
    """Draw the same aurora at video resolution or as a small UI thumbnail."""
    x = np.linspace(0, 1, width, dtype=np.float32)[None, :]
    y = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    rgb = np.empty((height, width, 3), dtype=np.float32)
    rgb[:] = (9, 10, 29)

    def light(intensity, color):
        for channel, amount in enumerate(color):
            rgb[:, :, channel] += intensity * amount

    light(np.exp(-7 * (x - 0.06) ** 2 - 9 * (y - 0.02) ** 2), (2, 43, 48))
    light(np.exp(-5 * (x - 0.86) ** 2 - 8 * (y - 0.15) ** 2), (29, 12, 57))
    light(np.exp(-5 * (x - 0.26) ** 2 - 22 * (y - 0.83) ** 2), (57, 16, 85))

    # Soft, overlapping waves with a fine luminous upper rim.
    for phase, color in [(0, (47, 21, 100)), (1, (94, 31, 100)), (2, (18, 83, 115))]:
        wave = 0.8 + 0.12 * np.sin(x * 5 - 1.4 + phase) + 0.035 * np.sin(x * 11 + phase)
        d = y - wave
        weight = 0.55 + 0.45 * np.cos(x * 5 - phase * 2)
        glow = np.exp(-np.abs(d) * np.where(d < 0, np.float32(40), np.float32(9)))
        light(weight * (glow + 0.36 * np.exp(-np.abs(d) * 270)), color)

    rng = np.random.default_rng(42)
    rgb += rng.normal(0, 1.5, (height, width, 1)).astype(np.float32)
    sky = Image.fromarray(rgb.clip(0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(sky, "RGBA")
    for u, v, strength in rng.random((int(width * 0.45), 3)):
        px, py = round(u * width), round(v * height)
        alpha = int(35 + strength**4 * 160)
        draw.point((px, py), (235, 248, 255, alpha))
        if strength > 0.93 and width > 800:
            draw.ellipse((px - 1, py - 1, px + 1, py + 1), (228, 238, 255, alpha // 2))
    return sky


def _photo(path: Path) -> Image.Image:
    """Fit the entire picture and fill spare space with a blurred copy."""
    try:
        with Image.open(path) as source:
            source.draft("RGB", (WIDTH, HEIGHT))
            ImageOps.exif_transpose(source, in_place=True)
            scale = min(WIDTH / source.width, HEIGHT / source.height)
            fit = max(1, round(source.width * scale)), max(1, round(source.height * scale))
            picture = source.convert("RGBA").resize(fit, Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError(f"Не удалось прочитать изображение «{path.name}»") from exc

    navy = Image.new("RGB", (WIDTH, HEIGHT), (7, 9, 25))
    opaque = Image.new("RGB", fit, (7, 9, 25))
    opaque.paste(picture, mask=picture.getchannel("A"))
    if fit == navy.size:
        background = opaque
    else:
        # Blur at a reduced resolution and dim just the margins.
        wash = ImageOps.fit(opaque, (320, 180)).filter(ImageFilter.GaussianBlur(8))
        background = Image.blend(wash.resize(navy.size), navy, .28)
        background.paste(opaque, ((WIDTH - fit[0]) // 2, (HEIGHT - fit[1]) // 2))
    # Keep a light tint on photos. Text gets its own translucent black panel.
    mask = Image.new("L", (1, HEIGHT))
    mask.putdata([round(38 + 78 * np.sin(y * np.pi / HEIGHT)) for y in range(HEIGHT)])
    return Image.composite(navy, background, mask.resize(navy.size))


def _with_panel(background: Image.Image, shape: Panel) -> Image.Image:
    """Alpha-composite a static translucent black panel onto a 1080p background."""
    overlay = Image.new("RGBA", background.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.rounded_rectangle(
        (shape.x, shape.y, shape.x + shape.width - 1, shape.y + shape.height - 1),
        radius=shape.radius, fill=(0, 0, 0, PANEL_OPACITY),
    )
    return Image.alpha_composite(background.convert("RGBA"), overlay).convert("RGB")


def _slideshow(work: Path, images: list[Path], seconds: float, progress: Callable[[float], None],
               prepared_images: bool = False, *,
               panel_intervals: list[tuple[float, float]] | None = None):
    # A short list of keyframes keeps FFmpeg's memory use independent of the
    # number of photos. Repeating a still holds it until its crossfade begins.
    count = len(images) or 1
    interval = seconds / count
    fade = min(FADE_MS / 1000, interval * 0.25)
    script = ["ffconcat version 1.0"]
    if count == 1 and panel_intervals:
        path = images[0] if images else None
        if prepared_images and path:
            plain_name = "slide0.jpg"
            panel_name = "slide0_panel.jpg"
            if path.resolve() != (work / plain_name).resolve():
                shutil.copyfile(path, work / plain_name)
            with Image.open(work / plain_name) as src:
                background = src.convert("RGB")
            _with_panel(background, LYRIC_PANEL).save(work / panel_name, quality=95)
        else:
            background = _photo(path) if path is not None else default_background()
            plain_name = "slide0.png"
            panel_name = "slide0_panel.png"
            background.save(work / plain_name, compress_level=1)
            _with_panel(background, LYRIC_PANEL).save(work / panel_name, compress_level=1)
        cursor = 0.0
        last_file = plain_name
        for start, end in panel_intervals:
            if start >= end:
                continue
            if start > cursor:
                script.extend([f"file {plain_name}", f"duration {start - cursor:.6f}"])
            script.extend([f"file {panel_name}", f"duration {end - start:.6f}"])
            cursor = end
            last_file = panel_name
        if seconds + 0.1 > cursor:
            script.extend([f"file {plain_name}", f"duration {seconds + 0.1 - cursor:.6f}"])
            last_file = plain_name
        script.append(f"file {last_file}")
        progress(0.06)
        (work / "slides.txt").write_text("\n".join(script) + "\n", encoding="ascii")
        return

    for i, path in enumerate(images or [None]):
        if prepared_images and path:
            # KYO already contains fitted and tinted 1080p JPEGs.
            name = f"slide{i}.jpg"
            if path.resolve() != (work / name).resolve():
                shutil.copyfile(path, work / name)
        else:
            background = _photo(path) if path is not None else default_background()
            name = f"slide{i}.png"
            background.save(work / name, compress_level=1)
        if i < count - 1:
            script.extend([f"file {name}", f"duration {interval - fade:.6f}",
                           f"file {name}", f"duration {fade:.6f}"])
        else:
            script.extend([f"file {name}", f"duration {interval + 0.1:.6f}", f"file {name}"])
        progress(0.06 * (i + 1) / count)
    (work / "slides.txt").write_text("\n".join(script) + "\n", encoding="ascii")


class _AmfError(RuntimeError):
    """Only an AMF video encoder failure merits a second render."""


def _ffmpeg_error(errors, *, amf: bool) -> RuntimeError:
    errors.seek(0)
    reason = errors.read().decode("utf-8", errors="replace").strip()
    # A single-pass job also reads the audio and writes the final container.
    # Don't re-encode on unrelated failures such as a full output disk.
    error = _AmfError if amf and "h264_amf" in reason.lower() else RuntimeError
    return error(f"Не удалось записать видео. FFmpeg: {reason[-1200:]}")


def _run_ffmpeg_single(
    args: list[str], work: Path, log_path: Path, seconds: float,
    progress: Callable[[float], None], flags: int,
) -> None:
    with log_path.open("w+b") as errors:
        with subprocess.Popen(args, cwd=work, stdout=subprocess.PIPE, stderr=errors,
                              creationflags=flags) as process:
            try:
                for line in process.stdout:
                    key, _, value = line.strip().partition(b"=")
                    if key == b"out_time_us" and value.isdigit():
                        progress(0.06 + 0.93 * min(1.0, int(value) / (seconds * 1_000_000)))
                if process.wait():
                    raise _ffmpeg_error(errors, amf="h264_amf" in args)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()


def _metadata_args(metadata: dict[str, str] | None) -> tuple[str, ...]:
    # Also suppress FFmpeg's automatic tag copying for --metadata-fields none.
    args: list[str] = ["-map_metadata", "-1"]
    for key, value in (metadata or {}).items():
        cleaned = str(value).replace("\0", "").strip()
        if cleaned:
            args.extend(["-metadata", f"{key}={cleaned}"])
    return tuple(args)


def _vocal_track_label(db: float, label_language: str) -> str:
    if db == 0.0:
        return "Оригинал" if label_language == "ru" else "Original"
    text = f"{db:g}"
    return f"Вокал {text} дБ" if label_language == "ru" else f"Vocals {text} dB"


def _audio_stream_metadata(vocal_tracks: tuple[float, ...], label_language: str) -> tuple[str, ...]:
    if not vocal_tracks:
        return ()
    backing_label = "Минус" if label_language == "ru" else "Instrumental"
    labels = [backing_label, *(_vocal_track_label(db, label_language) for db in vocal_tracks)]
    # TV identifies the two mixable streams by their exact handler names.
    # A reduced-vocal mix must never be treated as the original recording.
    roles = {}
    if 0.0 in vocal_tracks:
        roles = {0: "KYO Instrumental", 1 + vocal_tracks.index(0.0): "KYO Original"}
    args: list[str] = []
    for idx, label in enumerate(labels):
        args.extend([
            f"-disposition:a:{idx}", "default" if idx == 0 else "0",
            f"-metadata:s:a:{idx}", f"title={label}",
            f"-metadata:s:a:{idx}", f"handler_name={roles.get(idx, label)}",
        ])
    return tuple(args)


def _multi_audio_graph(
    bg_input: int, orig_input: int, pad_ms: int, vocal_tracks: tuple[float, ...],
) -> tuple[str, list[str]]:
    """Mix backing + gain * (original - backing) on the backing's sample clock."""
    count = len(vocal_tracks)
    align = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=N/SR/TB"
    delay = f"adelay={pad_ms}:all=1,apad"
    # Compute the difference once. When the original ends early only that
    # difference ends. Every selectable track retains the full backing.
    backgrounds = "".join(f"[bg{i}]" for i in range(count + 1))
    voices = "".join(f"[v{i}]" for i in range(1, count + 1))
    split = f",asplit={count}" if count > 1 else ""
    chains = [
        f"[{bg_input}:a:0]{align},asplit={count + 2}[invert]{backgrounds}",
        "[invert]volume=-1[neg]",
        f"[{orig_input}:a:0]{align}[orig]",
        f"[orig][neg]amix=inputs=2:duration=shortest:normalize=0{split}{voices}",
        f"[bg0]{delay}[a0]",
    ]
    labels = ["[a0]"]
    for index, db in enumerate(vocal_tracks, start=1):
        gain = 10 ** (db / 20.0)
        chains.append(
            f"[bg{index}][v{index}]amix=inputs=2:duration=first:normalize=0"
            f":weights='1 {gain:.9g}',{delay}[a{index}]"
        )
        labels.append(f"[a{index}]")
    return ";".join(chains), labels


def _render_parallel(
    ffmpeg: str, timing: str, instrumental: Path, pad_ms: int, seconds: float,
    total_frames: int, workers: int, encoder_name: str, encoder_args: tuple[str, ...],
    destination: Path, work: Path, progress: Callable[[float], None], flags: int,
    *, metadata_args: tuple[str, ...] = (), original: Path | None = None,
    vocal_tracks: tuple[float, ...] = (), audio_meta_args: tuple[str, ...] = (),
) -> None:
    bounds = _segment_bounds(total_frames, workers)
    done_frames = [0] * len(bounds)
    lock = threading.Lock()
    procs: set[subprocess.Popen] = set()
    cancel = threading.Event()
    wake = threading.Event()
    audio_out = work / "audio.m4a"
    extra_enc = ("-threads", "2") if encoder_name == "libx264" else ()

    def abort_all():
        cancel.set()
        with lock:
            active = list(procs)
        for proc in active:
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass

    def run_tracked(args: list[str], log_path: Path, seg_index: int | None = None,
                    seg_frames: int = 0, *, mux: bool = False):
        with log_path.open("w+b") as errors:
            # Serialize Popen on Windows so temporary inheritable stderr handles
            # never leak into sibling FFmpeg processes during concurrent spawns.
            with lock:
                if cancel.is_set():
                    return
                proc = subprocess.Popen(
                    args, cwd=work,
                    stdout=subprocess.PIPE if seg_index is not None else subprocess.DEVNULL,
                    stderr=errors, creationflags=flags,
                )
                procs.add(proc)
            with proc:
                try:
                    if seg_index is not None and proc.stdout is not None:
                        for line in proc.stdout:
                            if cancel.is_set():
                                proc.kill()
                                break
                            key, _, value = line.strip().partition(b"=")
                            if key == b"frame" and value.isdigit():
                                count = min(seg_frames, int(value))
                                with lock:
                                    if count > done_frames[seg_index]:
                                        done_frames[seg_index] = count
                                wake.set()
                    # The final mux runs on the caller's thread and emits no progress.
                    while True:
                        try:
                            rc = proc.wait(timeout=0.1 if mux else None)
                            break
                        except subprocess.TimeoutExpired:
                            progress(0.97)
                    if seg_index is not None and rc == 0 and not cancel.is_set():
                        with lock:
                            done_frames[seg_index] = seg_frames
                        wake.set()
                    if rc and not cancel.is_set():
                        raise _ffmpeg_error(errors, amf=seg_index is not None and encoder_name == "h264_amf")
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                    with lock:
                        procs.discard(proc)

    def encode_segment(index: int, start_frame: int, end_frame: int) -> Path:
        seg_frames = end_frame - start_frame
        seg_path = work / f"seg{index:02d}.mp4"
        vf = (
            "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setsar=1,"
            f"{timing},trim=start_frame={start_frame}:end_frame={end_frame},"
            f"ass=lyrics.ass,setpts=N/({FPS}*TB)"
        )
        args = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-progress", "pipe:1", "-f", "concat", "-i", "slides.txt",
            "-map", "0:v:0", "-vf", vf, "-r", str(FPS), "-frames:v", str(seg_frames),
            *encoder_args, *extra_enc, "-pix_fmt", "yuv420p",
            "-video_track_timescale", "90000",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-f", "mp4", str(seg_path.resolve()),
        ]
        run_tracked(args, work / f"render_seg{index:02d}.log", index, seg_frames)
        return seg_path

    def encode_audio() -> Path:
        inst_fmt = "ogg" if instrumental.suffix.lower() == ".opus" else "wav"
        if vocal_tracks and original is not None:
            graph, labels = _multi_audio_graph(0, 1, pad_ms, vocal_tracks)
            maps = [item for lbl in labels for item in ("-map", lbl)]
            args = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", inst_fmt, "-protocol_whitelist", "file,pipe", "-i", str(instrumental.resolve()),
                "-protocol_whitelist", "file,pipe", "-i", str(original.resolve()),
                "-filter_complex", graph, *maps, "-t", f"{seconds:.3f}",
                "-c:a", "aac", "-b:a", "256k", "-ac", "2",
                "-f", "mp4", str(audio_out.resolve()),
            ]
        else:
            args = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", inst_fmt, "-protocol_whitelist", "file,pipe", "-i", str(instrumental.resolve()),
                "-map", "0:a:0", "-af", f"adelay={pad_ms}:all=1,apad", "-t", f"{seconds:.3f}",
                "-c:a", "aac", "-b:a", "256k", "-ac", "2",
                "-f", "mp4", str(audio_out.resolve()),
            ]
        run_tracked(args, work / "render_audio.log")
        return audio_out

    # Run audio encoding concurrently with video segments so final mux is copy-only.
    with ThreadPoolExecutor(max_workers=len(bounds) + 1) as pool:
        audio_future = pool.submit(encode_audio)
        seg_futures = [
            pool.submit(encode_segment, idx, start, stop)
            for idx, (start, stop) in enumerate(bounds)
        ]
        all_futures = [audio_future, *seg_futures]
        try:
            while not all(f.done() for f in all_futures):
                wake.wait(0.1)
                wake.clear()
                with lock:
                    completed = sum(done_frames)
                # The callback also checks cancellation while FFmpeg is silent.
                progress(0.06 + 0.90 * min(1.0, completed / max(1, total_frames)))
                for fut in all_futures:
                    if fut.done() and fut.exception() is not None:
                        raise fut.exception()
            for fut in all_futures:
                fut.result()
        except BaseException:
            abort_all()
            raise

    segs = [fut.result() for fut in seg_futures]
    manifest = ["ffconcat version 1.0"]
    for seg, (start, stop) in zip(segs, bounds):
        manifest.append(f"file {seg.name}")
        manifest.append(f"duration {(stop - start) / FPS:.6f}")
    (work / "segs.txt").write_text("\n".join(manifest) + "\n", encoding="ascii")
    progress(0.97)
    mux_args = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-f", "concat", "-i", "segs.txt", "-i", audio_out.name,
        "-map", "0:v:0", "-map", "1:a",
        "-c:v", "copy", "-c:a", "copy", *audio_meta_args, *metadata_args, "-movflags", "+faststart",
        "-f", "mp4", str(destination.resolve()),
    ]
    run_tracked(mux_args, work / "render_mux.log", mux=True)


def render(project: Project, instrumental: Path, images: list[Path], destination: Path,
           work: Path, progress: Callable[[float], None], *, prepared_images: bool = False,
           original: Path | None = None, vocal_tracks: tuple[float, ...] = ()) -> None:
    """Render into a private destination. The caller publishes completed files."""
    from imageio_ffmpeg import get_ffmpeg_exe

    if vocal_tracks and original is None:
        raise ValueError("Для добавления вокальных дорожек в MP4 нужен исходный файл.")
    ffmpeg = get_ffmpeg_exe()
    seconds = (project.duration_ms + project.pad_ms) / 1000
    total_frames = max(1, round(seconds * FPS))
    progress(0)
    precomposite = len(images) <= 1
    panel_intervals = (
        [(((s.count_ms + 5) // 10) / 100, ((s.finish_ms + 5) // 10) / 100) for s in sections(project)]
        if precomposite else None
    )
    (work / "lyrics.ass").write_text(
        make_ass(project, include_lyric_panel=not precomposite), encoding="utf-8",
    )
    _slideshow(work, images, seconds, progress, prepared_images, panel_intervals=panel_intervals)
    timing = f"fps={FPS}" if len(images) < 2 else (
        f"framerate=fps={FPS}:interp_start=0:interp_end=255:flags=0"
    )
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    workers = _segment_count(total_frames)
    encoder_name, encoder_args = _select_video_encoder(ffmpeg)
    metadata_args = _metadata_args(project.metadata)
    audio_meta_args = _audio_stream_metadata(vocal_tracks, project.label_language)
    attempts = [(encoder_name, encoder_args)]
    if encoder_name != "libx264":
        attempts.append(("libx264", _X264_ARGS))

    for attempt_index, (name, enc_args) in enumerate(attempts):
        try:
            if workers > 1:
                _render_parallel(
                    ffmpeg, timing, instrumental, project.pad_ms, seconds, total_frames,
                    workers, name, enc_args, destination, work, progress, flags,
                    metadata_args=metadata_args, original=original,
                    vocal_tracks=vocal_tracks, audio_meta_args=audio_meta_args,
                )
            elif vocal_tracks and original is not None:
                vf = (
                    "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setsar=1,"
                    f"{timing},ass=lyrics.ass"
                )
                audio_graph, audio_labels = _multi_audio_graph(1, 2, project.pad_ms, vocal_tracks)
                graph = f"[0:v:0]{vf}[vout];{audio_graph}"
                audio_maps = [item for lbl in audio_labels for item in ("-map", lbl)]
                args = [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    "-progress", "pipe:1", "-f", "concat", "-i", "slides.txt",
                    "-f", "ogg" if instrumental.suffix.lower() == ".opus" else "wav",
                    "-protocol_whitelist", "file,pipe", "-i", str(instrumental.resolve()),
                    "-protocol_whitelist", "file,pipe", "-i", str(original.resolve()),
                    "-filter_complex", graph, "-map", "[vout]", *audio_maps,
                    "-t", f"{seconds:.3f}",
                    *enc_args, "-pix_fmt", "yuv420p",
                    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                    "-c:a", "aac", "-b:a", "256k", "-ac", "2",
                    *audio_meta_args, *metadata_args, "-movflags", "+faststart",
                    "-f", "mp4", str(destination.resolve()),
                ]
                _run_ffmpeg_single(args, work, work / "render.log", seconds, progress, flags)
            else:
                args = [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    "-progress", "pipe:1", "-f", "concat", "-i", "slides.txt",
                    "-f", "ogg" if instrumental.suffix.lower() == ".opus" else "wav",
                    "-protocol_whitelist", "file,pipe", "-i", str(instrumental.resolve()),
                    "-map", "0:v:0", "-map", "1:a:0",
                    "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setsar=1,"
                           f"{timing},ass=lyrics.ass",
                    "-af", f"adelay={project.pad_ms}:all=1,apad", "-t", f"{seconds:.3f}",
                    *enc_args, "-pix_fmt", "yuv420p",
                    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                    "-c:a", "aac", "-b:a", "256k", "-ac", "2", *metadata_args, "-movflags", "+faststart",
                    "-f", "mp4", str(destination.resolve()),
                ]
                _run_ffmpeg_single(args, work, work / "render.log", seconds, progress, flags)
            break
        except _AmfError:
            if attempt_index + 1 >= len(attempts):
                raise
    progress(1)


def extract_poster(video: Path, destination: Path) -> Path:
    """Extract the opening title-card keyframe from a rendered MP4 as JPEG."""
    from imageio_ffmpeg import get_ffmpeg_exe

    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    args = [
        get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-protocol_whitelist", "file,pipe", "-i", str(video.resolve()),
        "-map", "0:V:0", "-frames:v", "1", "-q:v", "2",
        # A literal %d in a folder or filename isn't an image sequence.
        "-update", "1", str(destination.resolve()),
    ]
    proc = subprocess.run(args, capture_output=True, creationflags=flags, timeout=15)
    if proc.returncode or not destination.is_file() or not destination.stat().st_size:
        reason = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Не удалось сохранить постер. FFmpeg: {reason[-1200:]}")
    return destination
