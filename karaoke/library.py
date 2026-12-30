"""A folder of self-contained songs. Only read their manifests while browsing."""

from __future__ import annotations

from dataclasses import dataclass
from math import sin
from pathlib import Path
import re
from unicodedata import normalize
from zlib import crc32

from PySide6.QtCore import QEvent, QFile, QFileSystemWatcher, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QStyle,
    QMenu, QMessageBox, QStyledItemDelegate, QToolTip, QVBoxLayout, QWidget,
)

from . import UI_FONT, package
from .widgets import INK, MINT, ShortLabel, button, icon

DEFAULT_FOLDER = Path(__file__).resolve().parents[1] / "Library"
DATA = Qt.ItemDataRole.UserRole


def _search_key(value):
    value = normalize("NFC", value).casefold().replace("ё", "е")
    return re.sub(r"[\W_]+", " ", value).strip()


def clock(ms):
    minutes, seconds = divmod(int(ms) // 1000, 60)
    return f"{minutes}:{seconds:02}"


@dataclass(frozen=True)
class Song:
    path: Path
    title: str
    artist: str
    duration: int

    @property
    def key(self):
        return _search_key(f"{self.artist} {self.title} {self.path.stem}")


class SongRow(QStyledItemDelegate):
    """Paint only visible rows, even in a large collection."""

    play = Signal(object)
    download = Signal(object)
    more = Signal(object, QPoint)

    def __init__(self, parent):
        super().__init__(parent)
        self.play_icon = icon("play", INK)
        self.download_icon = icon("download", "#c5d0e6")
        self.exporting = False

    def sizeHint(self, option, index):
        return QSize(100, 74)

    @staticmethod
    def target(rect):
        return QRect(rect.right() - 101, rect.top() + 16, 42, 42)

    def more_target(self, rect):
        return self.target(rect).translated(48, 0)

    def download_target(self, rect):
        return self.target(rect).translated(-50, 0)

    def helpEvent(self, event, view, option, index):
        if self.more_target(option.rect).contains(event.pos()):
            QToolTip.showText(event.globalPos(), self.more_tip, view)
            return True
        if self.download_target(option.rect).contains(event.pos()):
            QToolTip.showText(event.globalPos(), self.download_tip, view)
            return True
        return super().helpEvent(event, view, option, index)

    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if self.more_target(option.rect).contains(pos):
                self.more.emit(index.data(DATA), self.more_target(option.rect).bottomRight())
                return True
            if self.target(option.rect).contains(pos):
                self.play.emit(index.data(DATA).path)
                return True
            if self.download_target(option.rect).contains(pos):
                if not self.exporting:
                    self.download.emit(index.data(DATA).path)
                return True
        return super().editorEvent(event, model, option, index)

    def paint(self, painter, option, index):
        song = index.data(DATA)
        rect = option.rect
        x, y = rect.left(), rect.top()
        selected = option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#252e3d" if selected else "#191c26"))
        painter.drawRoundedRect(rect.adjusted(0, 3, -1, -3), 12, 12)

        # A stable, per-song waveform tile, independent of the original media.
        seed = crc32((song.artist + song.title).encode())
        gradient = QLinearGradient(x + 14, y + 13, x + 62, y + 61)
        hue = (155, 218, 263, 322, 184, 245)[seed % 6]
        gradient.setColorAt(0, QColor.fromHsv(hue, 168, 182))
        gradient.setColorAt(1, QColor.fromHsv((hue + 36) % 360, 185, 87))
        painter.setBrush(gradient)
        painter.drawRoundedRect(QRectF(x + 14, y + 13, 48, 48), 9, 9)
        painter.setPen(QPen(QColor("#ddffffff"), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for i in range(-4, 5):
            h = 2 + (12 - abs(i) * 2) * abs(sin(seed % 19 + i * 1.15))
            painter.drawLine(x + 38 + i * 4, round(y + 37 - h), x + 38 + i * 4, round(y + 37 + h))
        for text, dy, size, color in [(song.title, 14, 17, "#f5f6fc"),
                                      (song.artist or "—", 38, 14, "#abb4c9")]:
            font = QFont(UI_FONT)
            font.setPixelSize(size)
            if size == 17:
                font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(QColor(color))
            label = QRect(x + 78, y + dy, rect.width() - 330, 22)
            painter.drawText(label, Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, label.width()))
        target = self.target(rect)
        download = self.download_target(rect)
        painter.drawText(QRect(download.left() - 87, y, 65, rect.height()),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, clock(song.duration))
        painter.setPen(Qt.PenStyle.NoPen)
        center = self.more_target(rect).center()
        painter.setBrush(QColor("#eef3ff" if selected else "#aab5cd"))
        for dx in (-7, 0, 7):
            painter.drawEllipse(center + QPoint(dx, 0), 2, 2)
        painter.setBrush(QColor("#98ffe4" if selected else MINT))
        painter.drawEllipse(target.adjusted(2, 2, -2, -2))
        self.play_icon.paint(painter, target.adjusted(13, 11, -9, -11))
        painter.setOpacity(.4 if self.exporting else 1)
        painter.setBrush(QColor("#343e51" if selected else "#272d3b"))
        painter.drawEllipse(download.adjusted(2, 2, -2, -2))
        self.download_icon.paint(painter, download.adjusted(11, 11, -11, -11))
        painter.restore()


class Library(QWidget):
    play = Signal(object)
    download = Signal(object)
    removed = Signal(object)
    choose_folder = Signal()
    create = Signal()

    def __init__(self, t, folder: Path):
        super().__init__()
        self.t = t
        self.folder = folder
        self.skipped = []
        self.unavailable = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(12)
        top = QHBoxLayout()
        self.search = QLineEdit(objectName="search")
        self.search.addAction(icon("search", "#acb4c9"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.play_first)
        top.addWidget(self.search, 1)
        self.add = button("", self.create.emit, "plus")
        top.addWidget(self.add)
        layout.addLayout(top)
        summary = QHBoxLayout()
        self.count = QLabel(objectName="muted")
        self.warning = QLabel(objectName="muted")
        summary.addWidget(self.count)
        summary.addStretch()
        summary.addWidget(self.warning)
        layout.addLayout(summary)
        self.list = QListWidget(objectName="songs")
        self.list.setUniformItemSizes(True)
        self.list.setMouseTracking(True)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rows = SongRow(self.list)
        rows.play.connect(self.play)
        rows.download.connect(self.download)
        rows.more.connect(self.show_actions)
        self.list.setItemDelegate(rows)
        self.list.viewport().installEventFilter(self)
        self.list.itemActivated.connect(lambda item: self.play.emit(item.data(DATA).path))
        layout.addWidget(self.list, 1)
        self.empty = QLabel(objectName="muted", alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        layout.addWidget(self.empty, 1)
        bottom = QHBoxLayout()
        self.location = ShortLabel()
        self.change = button("", self.choose_folder.emit, "folder")
        self.reload = button("", self.scan, "reset")
        self.reload.setFixedWidth(44)
        bottom.addWidget(self.location, 1)
        bottom.addWidget(self.reload)
        bottom.addWidget(self.change)
        layout.addLayout(bottom)
        self.watcher = QFileSystemWatcher(self)
        self.refresh_timer = QTimer(self, singleShot=True, interval=250)
        self.refresh_timer.timeout.connect(self.scan)
        self.watcher.directoryChanged.connect(lambda _: self.refresh_timer.start())

    def translate(self):
        self.list.itemDelegate().download_tip = self.t("Экспорт")
        self.list.itemDelegate().more_tip = self.t("Действия")
        self.search.setPlaceholderText(self.t("Поиск по названию или исполнителю"))
        self.add.setText(" " + self.t("Добавить"))
        self.reload.setToolTip(self.t("Обновить список"))
        self.reload.setAccessibleName(self.reload.toolTip())
        self.change.setText(" " + self.t("Сменить папку"))
        self.location.show_text(str(self.folder))
        self.filter()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseMove:
            pos = event.position().toPoint()
            index = self.list.indexAt(pos)
            rect = self.list.visualRect(index)
            rows = self.list.itemDelegate()
            if index.isValid() and (rows.target(rect).contains(pos) or rows.more_target(rect).contains(pos) or
                                    (not rows.exporting and rows.download_target(rect).contains(pos))):
                obj.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                obj.unsetCursor()
        return False

    def show_actions(self, song, point):
        menu = QMenu(self)
        menu.setCursor(Qt.CursorShape.PointingHandCursor)
        menu.setStyleSheet("""
            QMenu { background: #20232d; color: #ffb1ab; border: 1px solid #444b5e; padding: 5px; }
            QMenu::item { padding: 9px 16px 9px 30px; border-radius: 6px; }
            QMenu::item:selected { background: #482c37; }
        """)
        remove = menu.addAction(icon("trash", "#ffb1ab"), self.t("Удалить из библиотеки"))
        remove.triggered.connect(lambda: self.remove_song(song))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.list.viewport().mapToGlobal(point) - QPoint(menu.sizeHint().width(), 0))

    def remove_song(self, song):
        path, t = song.path, self.t
        if path.parent != self.folder or path.suffix.casefold() != ".kyo":
            return
        title = t("Удалить из библиотеки")
        try:
            before = path.lstat()
            dialog = QMessageBox(QMessageBox.Icon.Warning, title, t("Удалить песню из библиотеки?"), parent=self)
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setInformativeText(t("Файл «{}» будет перемещён в корзину.").format(path.name))
            remove = dialog.addButton(t("В корзину"), QMessageBox.ButtonRole.DestructiveRole)
            cancel = dialog.addButton(t("Отменить"), QMessageBox.ButtonRole.RejectRole)
            for btn in (remove, cancel):
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
            dialog.setDefaultButton(cancel)
            dialog.setEscapeButton(cancel)
            dialog.exec()
            confirmed = dialog.clickedButton() is remove
            dialog.deleteLater()
            if not confirmed:
                return
            after = path.lstat()
            if (path.is_symlink() or not path.is_file() or before.st_ino != after.st_ino
                    or before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns):
                raise ValueError(t("Файл изменился. Обновите список и попробуйте снова."))
            if not QFile.moveToTrash(str(path))[0]:
                raise ValueError(t("Не удалось переместить файл в корзину."))
            self.removed.emit(path)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, title, str(error))
        self.scan()

    def showEvent(self, event):
        self.scan()
        self.search.setFocus()

    def hideEvent(self, event):
        self.refresh_timer.stop()
        if self.watcher.directories():
            self.watcher.removePaths(self.watcher.directories())

    def scan(self):
        songs = []
        self.skipped = []
        self.unavailable = False
        try:
            if self.folder == DEFAULT_FOLDER:
                self.folder.mkdir(exist_ok=True)
            for path in self.folder.iterdir():
                if path.suffix.casefold() != ".kyo":
                    continue
                try:
                    if not path.is_file():
                        continue
                    title, artist, duration = package.read_info(path)
                except (OSError, ValueError):
                    self.skipped.append(path.name)
                    continue
                songs.append(Song(path, title or path.stem, artist, duration))
        except OSError:
            self.unavailable = True
        watched = self.watcher.directories()
        if watched and str(self.folder) not in watched:
            self.watcher.removePaths(watched)
        if self.isVisible() and not self.watcher.directories():
            self.watcher.addPath(str(self.folder))
        self.list.clear()
        for song in sorted(songs, key=lambda s: (s.artist.casefold(), s.title.casefold(), s.path.name)):
            item = QListWidgetItem()
            item.setData(DATA, song)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{song.artist} {song.title}")
            item.setToolTip(song.path.name)
            self.list.addItem(item)
        self.translate()

    def filter(self):
        terms = _search_key(self.search.text()).split()
        count = duration = 0
        self.first = None
        for index in range(self.list.count()):
            item = self.list.item(index)
            song = item.data(DATA)
            key = song.key
            matches = all(part in key for part in terms)
            item.setHidden(not matches)
            if matches:
                if not count:
                    self.first = song.path
                duration += song.duration
                count += 1
        self.count.setText(self.t("Песен: {}").format(count) + ("   ·   " + clock(duration) if count else ""))
        self.warning.setText(self.t("Не удалось прочитать: {}").format(len(self.skipped)) if self.skipped else "")
        self.warning.setToolTip("\n".join(self.skipped))
        self.list.setVisible(bool(count))
        self.empty.setVisible(not count)
        message = ("Папка библиотеки недоступна." if self.unavailable else
                   "Ничего не найдено" if self.list.count() else
                   "Здесь появятся ваши караоке.\nСоздайте песню в формате KYO или выберите папку с файлами .kyo.")
        self.empty.setText(self.t(message))

    def play_first(self):
        if self.first:
            self.play.emit(self.first)
