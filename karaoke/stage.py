"""Live karaoke. Paint the current audio position, including after a seek or pause."""

from __future__ import annotations

from bisect import bisect_right
from functools import lru_cache, partial
from math import ceil
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, QThreadPool, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetricsF, QImage, QImageReader, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import QWidget

from . import UI_FONT
from .i18n import TIMER_LABELS
from .render import FADE_MS, HEIGHT, WIDTH, default_background
from .subtitles import (
    BREAK_PANEL, COUNTDOWN_PANEL, COUNTDOWN_Y, FONT_SIZE, LYRIC_PANEL, PANEL_OPACITY,
    ROW_Y, TEXT_WIDTH, Panel, _separator, sections, title_panel,
)
from .timeline import COUNTDOWN_SECONDS, Project

MINT = "#68f6cc"
SUNG = "#ffac14"
PREVIEW = "#cdd5df"


@lru_cache(maxsize=1)
def _sky() -> QImage:
    rgb = default_background().tobytes()
    return QImage(rgb, WIDTH, HEIGHT, QImage.Format.Format_RGB888).convertToFormat(
        QImage.Format.Format_RGB32
    )


def _slide(data: bytes | None, width: int, height: int) -> QImage:
    image = QImage()
    if data:
        # QImageReader releases the GIL during decoding in PySide 6.8.
        buffer = QBuffer()
        buffer.setData(data)
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        image = QImageReader(buffer, b"JPEG").read()
    if image.isNull():
        image = _sky()
    if image.width() == width and image.height() == height:
        return image
    scale = min(width / image.width(), height / image.height())
    target = QRectF(0, 0, image.width() * scale, image.height() * scale)
    target.moveCenter(QPointF(width / 2, height / 2))
    scaled = QImage(width, height, QImage.Format.Format_RGB32)
    with QPainter(scaled) as p:
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if target.toRect() != scaled.rect():
            # Fill the margins of a non-16:9 screen without cropping the photo.
            wash = image.scaled(48, 27, Qt.AspectRatioMode.IgnoreAspectRatio,
                                Qt.TransformationMode.SmoothTransformation)
            p.drawImage(scaled.rect(), wash)
        p.drawImage(target, image)
    return scaled


def _panel(p: QPainter, shape: Panel):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 0, 0, PANEL_OPACITY))
    p.drawRoundedRect(QRectF(shape.x, shape.y, shape.width, shape.height), shape.radius, shape.radius)
    p.setBrush(Qt.BrushStyle.NoBrush)


class _Row:
    """Rasterize each colour once. Only the clip edge changes while singing."""

    def __init__(self, chunks: tuple[str, ...], height=FONT_SIZE, spacing=0):
        font = QFont(UI_FONT)
        font.setBold(True)
        font.setPixelSize(height)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        metrics = QFontMetricsF(font)
        path = QPainterPath()
        self.spans = []
        advance = 0
        for chunk in chunks:
            part = QPainterPath()
            part.addText(advance, (metrics.ascent() - metrics.descent()) / 2, font, chunk)
            bounds = part.boundingRect()
            self.spans.append((bounds.left(), bounds.width()))
            path.addPath(part)
            advance += metrics.horizontalAdvance(chunk)
        self.scale = min(height / metrics.height(), TEXT_WIDTH / max(1, advance))
        self.w = ceil(advance * self.scale / 2) + 10
        self.h = height // 2 + 12
        self.ink = QPixmap(2 * self.w, 2 * self.h)
        self.ink.fill(Qt.GlobalColor.transparent)
        with QPainter(self.ink) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.translate(10, self.h)
            p.scale(self.scale, self.scale)
            p.fillPath(path, QColor("#080913"))

        # A three-pixel outline from the same glyph mask avoids tracing each
        # curve repeatedly on the frame where two new lines appear.
        self.outline = QPixmap(self.ink.size())
        self.outline.fill(Qt.GlobalColor.transparent)
        with QPainter(self.outline) as p:
            for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3), (-2, -2), (-2, 2), (2, -2), (2, 2)):
                p.drawPixmap(dx, dy, self.ink)
        self.layers = {}

    def layer(self, colour):
        if colour not in self.layers:
            pixmap = self.ink.copy()
            with QPainter(pixmap) as p:
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
                p.fillRect(pixmap.rect(), QColor(colour))
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOver)
                p.drawPixmap(0, 0, self.outline)
            self.layers[colour] = pixmap
        return self.layers[colour]

    def edge(self, words, now):
        for word, (start, width) in zip(words, self.spans):
            if now < word.end_ms:
                fraction = max(0, now - word.start_ms) / (word.end_ms - word.start_ms)
                return 10 + self.scale * (start + width * fraction)
        return self.w * 2

    def draw(self, p, y, colour="white", edge=0):
        origin = QPointF(WIDTH / 2 - self.w, y - self.h)
        if edge >= 2 * self.w:
            p.drawPixmap(origin, self.layer(SUNG))
        else:
            p.drawPixmap(origin, self.layer(colour))
            if edge:
                p.save()
                # Antialias a fractional pixel even when one vowel lasts several seconds.
                p.setBrushOrigin(origin)
                p.fillRect(QRectF(origin.x(), origin.y(), edge, 2 * self.h), QBrush(self.layer(SUNG)))
                p.restore()


class Stage(QWidget):
    def __init__(self, project: Project, images: list[Path], parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.project = project
        self.title_panel = title_panel(project)
        self.total_ms = project.duration_ms + project.pad_ms
        self.position_ms = 0
        self.sections = sections(project)
        self.ends = [s.finish_ms for s in self.sections]
        self.pairs = [[line[0].start_ms for line in s.lines[::2]] for s in self.sections]
        self.images = images or [None]
        # Bound decoded memory regardless of song length or number of photos.
        self._data = lru_cache(maxsize=2)(lambda path: path.read_bytes() if path else None)
        self._slide = lru_cache(maxsize=2)(_slide)
        self._pool = QThreadPool(self)
        self._prepared = None
        self._row = lru_cache(maxsize=10)(_Row)
        if not images:
            _sky()

    def set_position(self, ms: float):
        self.position_ms = max(0, min(ms, self.total_ms))
        self.update()

    def _background(self, p):
        interval = self.total_ms / len(self.images)
        index = min(int(self.position_ms / interval), len(self.images) - 1)
        ratio = self.devicePixelRatioF()
        size = round(self.width() * ratio), round(self.height() * ratio)
        p.drawImage(self.rect(), self._slide(self._data(self.images[index]), *size))
        if index + 1 == len(self.images):
            return
        # Decode and scale before the crossfade. The worker only owns bytes,
        # so closing the player can always remove the temporary files.
        data = self._data(self.images[index + 1])
        remaining = (index + 1) * interval - self.position_ms
        fade = min(FADE_MS, interval / 4)
        if remaining < fade:
            p.setOpacity(1 - remaining / fade)
            p.drawImage(self.rect(), self._slide(data, *size))
            p.setOpacity(1)
        elif self._prepared != (index, size) and not self._pool.activeThreadCount():
            self._prepared = (index, size)
            self._pool.start(partial(self._slide, data, *size))

    def _title(self, p, end):
        p.setOpacity(min(1, (end - self.position_ms) / 300))
        _panel(p, self.title_panel)
        artist = self.project.artist.upper()
        if artist:
            self._row((artist,), 60, 5).draw(p, 408, MINT)
        self._row((self.project.title,), 148).draw(p, 558 if artist else 510)

    def _interlude(self, p, section, index):
        _panel(p, BREAK_PANEL)
        label = TIMER_LABELS[self.project.label_language][int(index > 0)]
        self._row((label,), 64, 2).draw(p, 350, MINT)
        minutes, seconds = divmod(ceil((section.first_ms - self.position_ms) / 1000), 60)
        self._row((f"{minutes:02}:{seconds:02}",), 180).draw(p, 482)
        ratio = (self.position_ms - section.start_ms) / (section.count_ms - section.start_ms)
        bar = QRectF(518, 610, 884, 18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 79))
        p.drawRoundedRect(bar, 9, 9)
        p.setClipRect(bar.adjusted(0, 0, (ratio - 1) * bar.width(), 0))
        p.setBrush(QColor(MINT))
        p.drawRoundedRect(bar, 9, 9)

    def _countdown(self, p, remaining):
        _panel(p, COUNTDOWN_PANEL)
        ring = QRectF(892, COUNTDOWN_Y - 68, 136, 136)
        p.setPen(QPen(QColor(255, 255, 255, 49), 6))
        p.drawEllipse(ring)
        p.setPen(QPen(QColor(MINT), 6))
        p.drawArc(ring, 90 * 16, -round(360 * 16 * remaining / (COUNTDOWN_SECONDS * 1000)))
        self._row((str(ceil(remaining / 1000)),), 108).draw(p, COUNTDOWN_Y - 6)

    def _lyrics(self, p, section, index):
        _panel(p, LYRIC_PANEL)
        now = self.position_ms - self.project.pad_ms
        starts = self.pairs[index]
        pair = max(0, bisect_right(starts, now) - 1)
        for i in range(pair * 2, min(pair * 2 + 4, len(section.lines))):
            line = section.lines[i]
            parts = tuple(w.text + (_separator(w, line[j + 1]) if j + 1 < len(line) else "")
                          for j, w in enumerate(line))
            row = self._row(parts)
            y = ROW_Y[i % 4]
            if i // 2 == pair:
                row.draw(p, y, edge=row.edge(line, now) if now > line[0].start_ms else 0)
            else:
                show = starts[pair] if pair else section.count_ms - self.project.pad_ms
                if starts[pair + 1] - show >= 280:
                    p.setOpacity(min(1, (now - show) / 140))
                row.draw(p, y, PREVIEW)
        p.setOpacity(1)
        if self.position_ms < section.first_ms:
            self._countdown(p, section.first_ms - self.position_ms)

    def paintEvent(self, event):
        with QPainter(self) as p:
            self._background(p)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            scale = min(self.width() / WIDTH, self.height() / HEIGHT)
            p.save()
            p.translate((self.width() - WIDTH * scale) / 2, (self.height() - HEIGHT * scale) / 2)
            p.scale(scale, scale)
            index = bisect_right(self.ends, self.position_ms)
            if index < len(self.sections):
                section = self.sections[index]
                if self.position_ms < section.start_ms:
                    self._title(p, section.start_ms)
                elif self.position_ms < section.count_ms:
                    self._interlude(p, section, index)
                else:
                    self._lyrics(p, section, index)
            p.restore()

            border = max(1, round(2 * scale))
            height = max(2, round(6 * scale))
            track = QRectF(border, self.height() - height - border, self.width() - 2 * border, height)
            p.fillRect(track.adjusted(-border, -border, border, border), QColor("#080f1d"))
            p.fillRect(track, QColor("#48556b"))
            track.setWidth(track.width() * self.position_ms / self.total_ms)
            p.fillRect(track, QColor("#68c6b3"))
