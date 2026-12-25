"""Local rendering. All paths in FFmpeg filter expressions are private ASCII names."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
from typing import TYPE_CHECKING, Callable

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from .subtitles import make_ass

if TYPE_CHECKING:
    from .timeline import Project


WIDTH, HEIGHT, FPS = 1920, 1080, 30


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
    try:
        with Image.open(path) as source:
            source.draft("RGB", (WIDTH, HEIGHT))
            crop = ImageOps.fit(ImageOps.exif_transpose(source).convert("RGBA"),
                                (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError(f"Не удалось прочитать изображение «{path.name}»") from exc

    # Tint the centre a little more than the edges, to preserve contrast even
    # over a bright sky or a white image. Transparent pixels fall on navy.
    navy = Image.new("RGB", crop.size, (7, 9, 25))
    background = navy.copy()
    background.paste(crop, mask=crop.getchannel("A"))
    mask = Image.new("L", (1, HEIGHT))
    mask.putdata([round(95 + 68 * np.sin(y * np.pi / HEIGHT)) for y in range(HEIGHT)])
    return Image.composite(navy, background, mask.resize(crop.size))


def _slideshow(work: Path, images: list[Path], seconds: float, progress: Callable[[float], None]):
    # A short list of keyframes keeps FFmpeg's memory use independent of the
    # number of photos. Repeating a still holds it until its crossfade begins.
    count = len(images) or 1
    interval = seconds / count
    fade = min(0.85, interval * 0.25)
    script = ["ffconcat version 1.0"]
    for i, path in enumerate(images or [None]):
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


def render(project: Project, instrumental: Path, images: list[Path], destination: Path,
           work: Path, progress: Callable[[float], None]) -> None:
    """Render into a private destination. The caller publishes completed files."""
    from imageio_ffmpeg import get_ffmpeg_exe

    seconds = (project.duration_ms + project.pad_ms) / 1000
    progress(0)
    (work / "lyrics.ass").write_text(make_ass(project), encoding="utf-8")
    _slideshow(work, images, seconds, progress)
    timing = f"fps={FPS}" if len(images) < 2 else (
        f"framerate=fps={FPS}:interp_start=0:interp_end=255:flags=0"
    )
    args = [
        get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-progress", "pipe:1", "-f", "concat", "-i", "slides.txt",
        "-i", str(instrumental.resolve()), "-map", "0:v:0", "-map", "1:a:0",
        "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setsar=1,"
               f"{timing},ass=lyrics.ass",
        "-af", f"adelay={project.pad_ms}:all=1,apad", "-t", f"{seconds:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:a", "aac", "-b:a", "256k", "-ac", "2", "-movflags", "+faststart",
        "-f", "mp4", str(destination.resolve()),
    ]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with (work / "render.log").open("w+b") as errors:
        with subprocess.Popen(args, cwd=work, stdout=subprocess.PIPE, stderr=errors,
                              creationflags=flags) as process:
            try:
                for line in process.stdout:
                    key, _, value = line.strip().partition(b"=")
                    if key == b"out_time_us" and value.isdigit():
                        progress(0.06 + 0.93 * min(1.0, int(value) / (seconds * 1_000_000)))
                if process.wait():
                    errors.seek(0)
                    reason = errors.read().decode("utf-8", errors="replace").strip()
                    raise RuntimeError(f"Не удалось записать видео. FFmpeg: {reason[-1200:]}")
            finally:
                if process.poll() is None:
                    process.kill()
    progress(1)
