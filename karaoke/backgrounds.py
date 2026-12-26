"""Image folder discovery shared by the desktop preview and the converter."""

from pathlib import Path
import re

IMAGES = "png jpg jpeg webp bmp".split()


def folder_photos(folder: Path) -> list[Path]:
    def natural(path):
        return [int(s) if s.isdecimal() else s for s in re.split(r"(\d+)", path.name.casefold())]

    paths = sorted((p for p in folder.iterdir()
                    if p.suffix[1:].lower() in IMAGES and p.is_file()), key=natural)
    if not paths:
        raise ValueError("В папке нет поддерживаемых изображений.")
    return paths


def slideshow(folder: Path, duration_ms: int, maximum: int) -> list[Path]:
    # Sample the entire folder in filename order, including both endpoints.
    # An explicit list of individual pictures always keeps the user's order.
    photos = folder_photos(folder)
    count = min(maximum, max(2, round(duration_ms / 8000)))
    if len(photos) <= count:
        return photos
    return [photos[round(i * (len(photos) - 1) / (count - 1))] for i in range(count)]
