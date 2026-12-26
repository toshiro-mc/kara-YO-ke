"""Local rendering. All paths in FFmpeg filter expressions are private ASCII names."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from .subtitles import make_ass
from .timeline import FPS, Project


WIDTH, HEIGHT = 1920, 1080
FADE_MS = 1_200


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


def _slideshow(work: Path, images: list[Path], seconds: float, progress: Callable[[float], None],
               prepared_images: bool = False):
    # A short list of keyframes keeps FFmpeg's memory use independent of the
    # number of photos. Repeating a still holds it until its crossfade begins.
    count = len(images) or 1
    interval = seconds / count
    fade = min(FADE_MS / 1000, interval * 0.25)
    script = ["ffconcat version 1.0"]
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


def render(project: Project, instrumental: Path, images: list[Path], destination: Path,
           work: Path, progress: Callable[[float], None], *, prepared_images: bool = False) -> None:
    """Render into a private destination. The caller publishes completed files."""
    from imageio_ffmpeg import get_ffmpeg_exe

    seconds = (project.duration_ms + project.pad_ms) / 1000
    progress(0)
    (work / "lyrics.ass").write_text(make_ass(project), encoding="utf-8")
    _slideshow(work, images, seconds, progress, prepared_images)
    timing = f"fps={FPS}" if len(images) < 2 else (
        f"framerate=fps={FPS}:interp_start=0:interp_end=255:flags=0"
    )
    args = [
        get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-progress", "pipe:1", "-f", "concat", "-i", "slides.txt",
        "-f", "ogg" if instrumental.suffix.lower() == ".opus" else "wav", "-protocol_whitelist", "file,pipe",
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
