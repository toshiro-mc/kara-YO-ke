"""Local desktop front end. The converter runs in a separate process."""

from __future__ import annotations

import json
import math
from pathlib import Path
import sys

from PySide6.QtCore import (
    QDir, QEvent, QLibraryInfo, QProcess, QRectF, QSize, QStandardPaths, Qt, QTemporaryFile, QThread,
    QTimer, QTranslator, QUrl, Signal,
)
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QIcon, QImage, QImageReader, QLinearGradient,
    QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from . import APP_NAME, i18n
from .backgrounds import IMAGES, folder_photos
from .instrumental import export_instrumental, export_video
from .library import DEFAULT_FOLDER, Library
from .queue_ui import QueuePanel, Track
from .render import default_background
from .tv_ui import TVAccess
from .widgets import INK, MINT, ShortLabel, button, icon

ROOT = Path(__file__).resolve().parents[1]
AUDIO = "mp3 wav flac m4a ogg opus aac wma".split()
LYRICS = (".lrc", ".txt")
LANGUAGES = {
    "auto": "Определить автоматически", "ru": "Русский", "en": "Английский",
    "es": "Испанский", "it": "Итальянский", "de": "Немецкий", "fr": "Французский",
    "uk": "Украинский", "pt": "Португальский", "zh": "Китайский", "ko": "Корейский",
    "ja": "Японский", "tr": "Турецкий",
}
MODELS = {"turbo": "Whisper Turbo · выше точность", "small": "Whisper Small · меньше памяти"}

STYLE = """
QWidget { color: #f3f5fc; font: 15px "Segoe UI"; }
QWidget#main, QDialog, QMessageBox { background: #101218; }
QLabel { background: transparent; }
QLabel#title { font-size: 26px; font-weight: 700; }
QLabel#heading { font-size: 17px; font-weight: 600; }
QLabel#muted { color: #acb1c2; font-size: 14px; }
QFrame#rule { background: #292c36; max-height: 1px; min-height: 1px; }
QPushButton, QComboBox {
    font-weight: 600; padding: 8px 16px; border-radius: 9px;
    background: #20232d; border: 1px solid #323644;
}
QPushButton:hover, QComboBox:hover { background: #2b303c; }
QComboBox { combobox-popup: 0; }
QComboBox:disabled { color: #9399a8; }
QComboBox#uiLanguage { font-size: 13px; padding: 5px 9px; }
QComboBox::drop-down { width: 22px; border: 0; }
QComboBox QAbstractItemView { background: #191c25; border: 1px solid #363b49; outline: 0; }
QComboBox QAbstractItemView::item { background: #191c25; min-height: 32px; padding: 0 12px; }
QComboBox QAbstractItemView::item:selected { color: #68f6cc; background: #173331; }
QComboBox#uiLanguage QAbstractItemView { font-size: 13px; font-weight: 600; }
QComboBox#uiLanguage QAbstractItemView::item { padding: 0 6px; }
QPushButton:pressed { background: #191c24; }
QPushButton:focus, QComboBox:focus, QListWidget:focus { border-color: #68f6cc; }
QPushButton#primary {
    background: #68f6cc; border: 1px solid #68f6cc; color: #06231c;
    font-size: 16px; padding: 12px 25px;
}
QPushButton#primary:hover { background: #91ffdf; }
QPushButton#primary:pressed { background: #49d9b0; }
QPushButton#primary:focus { border-color: white; }
QPushButton:disabled, QPushButton#primary:disabled {
    color: #9399a8; background: #232731; border-color: #232731;
}
QPushButton#tab { border: 1px solid transparent; background: transparent; padding: 8px 11px; color: #b6bccd; }
QPushButton#tab:hover { color: #fff; background: #20232d; }
QPushButton#tab:checked { color: #68f6cc; background: #173331; }
QPushButton#tab:focus { border-color: #3a685e; }
QLineEdit#search {
    background: #191c26; padding: 10px 12px; border: 1px solid #363b49;
    border-radius: 11px; font-size: 16px; selection-background-color: #334054;
}
QLineEdit#search:focus { border-color: #68f6cc; }
QListWidget#songs { border: none; background: transparent; padding: 0; outline: 0; }
QListWidget#queue { border-radius: 10px; outline: 0; }
QListWidget#queue::item { border-radius: 6px; padding: 7px; }
QListWidget#queue::item:selected { background: #29364a; }
QCheckBox { spacing: 7px; }
QCheckBox::indicator { width: 15px; height: 15px; border: 1px solid #688297; border-radius: 4px; }
QCheckBox::indicator:checked { background: #68f6cc; border: 3px solid #295d52; width: 11px; height: 11px; }
QProgressBar { background: #292d3a; border: none; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: #68f6cc; border-radius: 3px; }
QProgressBar#total::chunk { background: #b493ff; }
QScrollBar:vertical { width: 10px; background: transparent; }
QScrollBar::handle:vertical { background: #465166; min-height: 24px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QListWidget, QPlainTextEdit {
    background: #191c25; border: 1px solid #363b49; padding: 4px;
    selection-background-color: #334054; selection-color: white;
}
QListWidget::item { padding: 6px; }
"""

def line():
    return QFrame(objectName="rule")


def file_filter(name, extensions):
    return name + " (" + " ".join("*." + ext for ext in extensions) + ")"


def pick_images(parent, t):
    names, _ = QFileDialog.getOpenFileNames(
        parent, t("Выберите фоны"), "", file_filter(t("Изображения"), IMAGES),
    )
    return list(map(Path, names))


def saved_path(value, *, directory=False):
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    try:
        if directory:
            return path if path.is_dir() else None
        if path.suffix[1:].lower() in IMAGES and path.is_file():
            return path
    except (OSError, ValueError):
        pass  # A removable drive or an old path may no longer be accessible.
    return None


def preview(path=None):
    if path:
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        reader.setScaledSize(reader.size().scaled(192, 108, Qt.AspectRatioMode.KeepAspectRatio))
        source = reader.read()
    else:
        sky = default_background(192, 108)
        source = QImage(sky.tobytes(), 192, 108, QImage.Format.Format_RGB888)
    pix = QPixmap(192, 108)
    pix.fill(Qt.GlobalColor.transparent)
    with QPainter(pix) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(pix.rect()), 14, 14)
        p.setClipPath(clip)
        p.fillRect(pix.rect(), QColor("#20232d"))
        if not source.isNull():
            scaled = source.scaled(pix.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                   Qt.TransformationMode.SmoothTransformation)
            p.drawImage((192 - scaled.width()) // 2, (108 - scaled.height()) // 2, scaled)
    pix.setDevicePixelRatio(2)
    return pix


class Selector(QComboBox):
    def __init__(self, name=""):
        super().__init__(objectName=name)
        self.arrow = icon("down", "#acb1c2")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view().viewport().setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            self.arrow.paint(painter, self.width() - 25, self.height() // 2 - 8, 16, 16)


class AudioButton(QPushButton):
    """Keyboard-accessible file chooser with decorative waveforms."""

    def __init__(self, t):
        super().__init__()
        self.t = t
        self.song = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(150)

    def paintEvent(self, event):
        active = self.underMouse() or self.hasFocus() or self.isDown()
        w, h = self.width(), self.height()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            bg = QLinearGradient(0, 0, w, h)
            bg.setColorAt(0, QColor("#172932"))
            bg.setColorAt(.5, QColor("#191d2a"))
            bg.setColorAt(1, QColor("#262239"))
            p.setBrush(bg)
            p.setPen(QPen(QColor(MINT if active else "#384052"), 1.2))
            p.drawRoundedRect(QRectF(1, 1, w - 2, h - 2), 17, 17)
            p.setPen(Qt.PenStyle.NoPen)
            n = int((w * .19 if self.song else (w - 300) / 2) / 7)
            for side, color in enumerate([MINT, "#b493ff"]):
                for i in range(n):
                    u = (i + 1) / n
                    x = 7 * i + 8
                    wave = .48 + .28 * math.sin(13 * u + side) + .24 * math.cos(40 * u)
                    amp = 3 + min(h * .55, 140) * wave * (1 - u**2)
                    tint = QColor(color)
                    tint.setAlphaF(.72 * (1 - u**2))
                    p.setBrush(tint)
                    p.drawRoundedRect(QRectF(w - x - 3 if side else x, (h - amp) / 2, 3, amp), 1.5, 1.5)

            def label(text, y, size, bold, color):
                font = QFont("Segoe UI")
                font.setPixelSize(size)
                if bold:
                    font.setWeight(QFont.Weight.DemiBold)
                p.setFont(font)
                p.setPen(QColor(color))
                text = p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, int(w * .59))
                p.drawText(QRectF(0, h / 2 + y - 18, w, 36), Qt.AlignmentFlag.AlignCenter, text)

            label(self.song.stem if self.song else self.t("Перетащите песни сюда"), -43, 23, True, "#f5f6fe")
            label(self.song.suffix[1:].upper() if self.song else self.t("MP3, WAV, FLAC, M4A и другие форматы"),
                  -12, 14, False, "#acb4c9")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#91ffdf" if active else MINT) if not self.song else QColor("#343a4b"))
            p.drawRoundedRect(QRectF(w / 2 - 82, h / 2 + 21, 164, 41), 10, 10)
            label(self.t("Заменить файл" if self.song else "Выбрать файлы"), 41, 15, True,
                  "#fff" if self.song else INK)


def adjacent_lyrics(song: Path) -> Path | None:
    """Prefer a matching .lrc/.txt beside the song; use lyrics.lrc/.txt only for single-song folders."""
    for ext in LYRICS:
        same = song.with_suffix(ext)
        if same.is_file():
            return same
    for ext in LYRICS:
        fallback = song.with_name("lyrics" + ext)
        if fallback.is_file():
            try:
                if not any(path != song and path.suffix[1:].lower() in AUDIO
                           for path in song.parent.iterdir()):
                    return fallback
            except OSError:
                pass
    return None


def edit_lyrics(parent, lyrics: str | Path | None):
    from .alignment import read_text

    t = parent.t
    dialog = QDialog(parent, windowTitle=t("Текст песни"))
    dialog.resize(560, 480)
    box = QVBoxLayout(dialog)
    box.setContentsMargins(22, 22, 22, 22)
    box.setSpacing(14)
    box.addWidget(QLabel(t("Вставьте текст целиком. Повторите припевы в порядке исполнения."),
                         objectName="muted", wordWrap=True))
    editor = QPlainTextEdit()
    editor.setPlaceholderText(t("Оставьте поле пустым для автоматического распознавания."))
    box.addWidget(editor)
    path = None

    def load(file):
        nonlocal path
        try:
            text = read_text(file)
        except (OSError, UnicodeError) as e:
            QMessageBox.warning(dialog, t("Не удалось прочитать текст"), t(str(e)))
            return
        path = file
        editor.setPlainText(text)

    def choose():
        name, _ = QFileDialog.getOpenFileName(dialog, t("Текст песни"), "", t("Текст (*.txt *.lrc)"))
        if name:
            load(Path(name))

    if isinstance(lyrics, Path):
        load(lyrics)
    elif lyrics:
        editor.setPlainText(lyrics)
    row = QHBoxLayout()
    row.addWidget(button(t("Открыть TXT / LRC"), choose, "folder"))
    row.addWidget(button(t("Очистить"), editor.clear))
    row.addStretch()
    row.addWidget(button(t("Готово"), dialog.accept, primary=True))
    box.addLayout(row)
    accepted = dialog.exec()
    dialog.deleteLater()
    if not accepted:
        return lyrics
    if not editor.toPlainText().strip():
        return None
    return path if path and not editor.document().isModified() else editor.toPlainText()


def edit_images(parent, paths):
    t = parent.t
    dialog = QDialog(parent, windowTitle=t("Фон видео"))
    dialog.resize(510, 420)
    box = QVBoxLayout(dialog)
    box.setContentsMargins(22, 22, 22, 22)
    box.setSpacing(16)
    box.addWidget(QLabel(t("Для смены порядка перетащите изображения."), objectName="muted"))
    items = QListWidget()
    items.setIconSize(QSize(80, 45))
    items.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
    box.addWidget(items)

    def append(images):
        for path in images:
            item = QListWidgetItem(QIcon(preview(path)), path.name, items)
            item.setToolTip(str(path))
            item.setData(Qt.ItemDataRole.UserRole, str(path))

    append(paths)
    items.setCurrentRow(0)
    actions = QHBoxLayout()
    actions.addWidget(button(t("Добавить"), lambda: append(pick_images(dialog, t)), "plus"))
    actions.addWidget(button(t("Убрать"), lambda: items.takeItem(items.currentRow())))
    actions.addWidget(button(t("Очистить"), items.clear))
    actions.addStretch()
    actions.addWidget(button(t("Готово"), dialog.accept, primary=True))
    box.addLayout(actions)
    accepted = dialog.exec()
    dialog.deleteLater()
    if accepted:
        return [Path(items.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(items.count())]
    return paths


def choose_export(parent, source):
    t = parent.t
    dialog = QDialog(parent, windowTitle=t("Экспорт"))
    box = QVBoxLayout(dialog)
    box.setContentsMargins(24, 20, 24, 20)
    box.setSpacing(12)
    box.addWidget(QLabel(t("Что сохранить?"), objectName="heading"))
    song = ShortLabel()
    song.show_text(source.stem)
    box.addWidget(song)
    for kind, label, symbol in (("audio", "Только минус", "create"), ("video", "Видео MP4", "film")):
        action = button(t(label), lambda checked=False, k=kind: dialog.done(1 if k == "audio" else 2), symbol)
        action.setMinimumSize(320, 48)
        box.addWidget(action)
    box.addWidget(button(t("Отменить"), dialog.reject))
    result = dialog.exec()
    dialog.deleteLater()
    return {1: "audio", 2: "video"}.get(result)


class ExportJob(QThread):
    progress = Signal(int)

    def __init__(self, source, destination, overwrite, video):
        super().__init__()
        self.source, self.destination, self.overwrite = source, destination, overwrite
        self.error = ""
        self.video = video
        self.cancelled = False
        self.percent = 0

    def report(self, fraction):
        if self.isInterruptionRequested():
            raise InterruptedError()
        percent = int(fraction * 100)
        if percent != self.percent:
            self.percent = percent
            self.progress.emit(percent)

    def run(self):
        try:
            if self.video:
                export_video(self.source, self.destination, overwrite=self.overwrite, progress=self.report)
            else:
                export_instrumental(self.source, self.destination, overwrite=self.overwrite)
        except InterruptedError:
            self.cancelled = True
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__


class Window(QWidget):
    def __init__(self):
        super().__init__(objectName="main")
        self.resize(844, 680)
        self.setMinimumWidth(800)
        self.setAcceptDrops(True)
        preferences = i18n.load_settings()
        photos = preferences.get("images")
        self.images = [p for item in photos if (p := saved_path(item))] if isinstance(photos, list) else []
        self.image_folder = saved_path(preferences.get("image_folder"), directory=True)
        if self.image_folder:
            try:
                self.images = folder_photos(self.image_folder)
            except (OSError, ValueError):
                self.image_folder = None
        self.lyrics: str | Path | None = None
        self.temp_text = None
        self.temp_files = []
        self.batch_mode = False
        self.output = saved_path(preferences.get("output"), directory=True)
        language, model = preferences.get("song_language"), preferences.get("model")
        self.language = language if isinstance(language, str) and language in LANGUAGES else "auto"
        self.model = model if isinstance(model, str) and model in MODELS else "turbo"
        self.ui_language = preferences["ui_language"]
        self.qt_translator = QTranslator(self)
        self.qt_translator.load("qtbase_ru", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
        if self.ui_language == "ru":
            QApplication.installTranslator(self.qt_translator)
        self.worker = self.result = None
        self.export_job = None
        self.closing = False

        box = QVBoxLayout(self)
        box.setContentsMargins(32, 20, 32, 20)
        box.setSpacing(0)
        head = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(icon("wave", INK).pixmap(38, 38))
        head.addWidget(logo)
        head.addSpacing(12)
        self.title = QLabel(APP_NAME, objectName="title")
        head.addWidget(self.title)
        head.addSpacing(8)
        head.addStretch()
        self.pages = QStackedWidget()
        self.create_page = QWidget()
        self.pages.addWidget(self.create_page)
        folder = saved_path(preferences.get("library"), directory=True) or DEFAULT_FOLDER
        self.library = Library(self.t, folder)
        self.library.play.connect(self.open_path)
        self.library.download.connect(self.export)
        self.library.removed.connect(self.removed_from_library)
        self.library.create.connect(self.new_kyo)
        self.library.choose_folder.connect(self.choose_library)
        self.tv = TVAccess(self)
        self.pages.addWidget(self.library)
        self.tabs = QButtonGroup(self)
        for index in range(self.pages.count()):
            tab = QPushButton(objectName="tab", checkable=True)
            tab.setCursor(Qt.CursorShape.PointingHandCursor)
            self.tabs.addButton(tab, index)
            head.addWidget(tab)
        self.tabs.button(0).setChecked(True)
        self.tabs.idClicked.connect(self.pages.setCurrentIndex)
        head.addStretch()
        head.addSpacing(8)
        self.ui_select = Selector("uiLanguage")
        self.ui_select.addItem("EN", "en")
        self.ui_select.addItem("RU", "ru")
        self.ui_select.setCurrentIndex(self.ui_select.findData(self.ui_language))
        self.ui_select.setFixedWidth(66)
        self.ui_select.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ui_select.currentIndexChanged.connect(self.change_ui_language)
        head.addWidget(self.ui_select)
        head.addSpacing(10)
        self.settings = button("", self.configure, "tune")
        head.addWidget(self.settings)
        box.addLayout(head)
        box.addSpacing(14)
        box.addWidget(self.pages, 1)
        self.export_panel = QWidget()
        export_row = QHBoxLayout(self.export_panel)
        export_row.setContentsMargins(0, 10, 0, 0)
        self.export_note = ShortLabel()
        self.export_bar = QProgressBar(textVisible=False)
        self.export_stop = button("", self.cancel_export)
        export_row.addWidget(self.export_note, 2)
        export_row.addWidget(self.export_bar, 1)
        export_row.addWidget(self.export_stop)
        self.export_panel.hide()
        box.addWidget(self.export_panel)
        self.export_timer = QTimer(self, singleShot=True, interval=5000)
        self.export_timer.timeout.connect(self.export_panel.hide)
        box = QVBoxLayout(self.create_page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.audio = AudioButton(self.t)
        self.audio.clicked.connect(self.pick_song)
        self.append_song = button("", lambda: self.pick_song(append=True), "plus")
        self.append_song.setFixedWidth(44)
        overlay = QVBoxLayout(self.audio)
        overlay.addWidget(self.append_song, 0, Qt.AlignmentFlag.AlignRight)
        overlay.addStretch()
        self.sources = QStackedWidget()
        self.sources.addWidget(self.audio)
        self.queue = QueuePanel(self)
        self.sources.addWidget(self.queue)
        self.pending = []
        box.addWidget(self.sources, 1)

        self.format_select = Selector("format")
        self.format_select.addItem("", "mp4")
        self.format_select.addItem("", "kyo")
        self.format_select.setCurrentIndex(1 if preferences.get("format") == "kyo" else 0)
        self.format_select.setCursor(Qt.CursorShape.PointingHandCursor)
        self.format_select.currentIndexChanged.connect(self.change_format)
        self.format_note = ShortLabel()
        self.vocals = QCheckBox()
        self.vocals.setChecked(preferences.get("include_vocals", True) is True)
        self.vocals.setCursor(Qt.CursorShape.PointingHandCursor)
        self.vocals.toggled.connect(self.change_vocals)
        self.text_button = button("", self.change_lyrics, "plus")
        self.lyrics_note = ShortLabel()
        self.label_select = Selector("labelLanguage")
        for code in i18n.TIMER_LABELS:
            self.label_select.addItem(self.t(LANGUAGES[code]), code)
        self.label_select.setCurrentIndex(self.label_select.findData(preferences["label_language"]))
        self.label_select.setCursor(Qt.CursorShape.PointingHandCursor)
        self.label_select.currentIndexChanged.connect(self.change_label_language)
        self.label_note = ShortLabel()
        self.background = button("", self.backgrounds, "plus")
        self.photo_folder = button("", self.choose_photo_folder, "folder")
        self.photo_folder.setFixedWidth(44)
        self.cover = QLabel()
        self.back_note = ShortLabel()
        self.directory = button("", self.destination, "folder")
        self.reset_directory = button("", lambda: self.set_destination(None))
        self.reset_directory.setIcon(icon("reset"))
        self.reset_directory.setFixedWidth(44)
        self.out_note = ShortLabel()
        self.inputs = (self.settings, self.audio, self.queue, self.text_button, self.label_select, self.format_select,
                       self.vocals, self.photo_folder,
                       self.background, self.directory, self.reset_directory, self.library.change, self.library.add)
        self.headings = {}
        for heading, detail, action in (
            ("Формат", self.format_note, self.format_select),
            ("Текст песни", self.lyrics_note, self.text_button),
            ("Язык надписей", self.label_note, self.label_select),
            ("Фон видео", self.back_note, self.background),
            ("Папка для видео", self.out_note, self.directory),
        ):
            row = QHBoxLayout()
            row.setContentsMargins(0, 8, 0, 8)
            row.setSpacing(18)
            action.setMinimumWidth(178)
            info = QVBoxLayout()
            info.setSpacing(3)
            self.headings[heading] = QLabel(objectName="heading")
            info.addWidget(self.headings[heading])
            info.addWidget(detail)
            row.addLayout(info, 1)
            if detail is self.format_note:
                row.addWidget(self.vocals)
            if detail is self.back_note:
                row.addWidget(self.cover)
                row.addWidget(self.photo_folder)
            if detail is self.out_note:
                row.addWidget(self.reset_directory)
            row.addWidget(action)
            box.addLayout(row)
            box.addWidget(line())

        box.addSpacing(14)
        foot = QHBoxLayout()
        foot.setSpacing(14)
        status = QVBoxLayout()
        self.note = ShortLabel()
        self.bar = QProgressBar(textVisible=False)
        status.addWidget(self.note)
        status.addWidget(self.bar)
        foot.addLayout(status, 1)
        self.download = button("", lambda: self.export(self.result), "download")
        self.download.setFixedWidth(44)
        foot.addWidget(self.download)
        self.reveal = button("", lambda: self.open_path(self.result.parent), "folder")
        foot.addWidget(self.reveal)
        self.go = button("", self.start, "film", primary=True)
        self.stop = button("", self.cancel)
        foot.addWidget(self.go)
        foot.addWidget(self.stop)
        box.addLayout(foot)
        self.refresh()

    def t(self, message):
        return i18n.translate(message, self.ui_language)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Show and isinstance(obj, QAbstractButton):
            obj.setCursor(Qt.CursorShape.PointingHandCursor)
        return False

    @property
    def label_language(self):
        return self.label_select.currentData()

    @property
    def is_kyo(self):
        return self.format_select.currentData() == "kyo"

    def change_format(self):
        i18n.save_settings(format=self.format_select.currentData())
        self.refresh()

    def change_vocals(self):
        i18n.save_settings(include_vocals=self.vocals.isChecked())
        self.refresh()

    def new_kyo(self):
        self.tabs.button(0).click()
        self.format_select.setCurrentIndex(self.format_select.findData("kyo"))
        self.pick_song()

    def change_label_language(self):
        i18n.save_settings(label_language=self.label_language)
        self.refresh()

    def change_ui_language(self):
        self.ui_language = self.ui_select.currentData()
        if self.ui_language == "ru":
            QApplication.installTranslator(self.qt_translator)
        else:
            QApplication.removeTranslator(self.qt_translator)
        i18n.save_settings(ui_language=self.ui_language)
        self.translate_controls()

    def show_status(self, message, value=None):
        self.status = (message, value)
        prefix = f"{value}%   " if value is not None else ""
        if self.queue.active is not None:
            prefix = f"{self.queue.active + 1}/{len(self.queue.tracks)}   " + prefix
        self.note.show_text(prefix + self.t(message))
        if self.result:
            self.note.setToolTip(str(self.result))

    def translate_controls(self):
        # A language switch must never reset a conversion or its result.
        t = self.t
        self.setWindowTitle(APP_NAME)
        self.tabs.button(0).setText(t("Создать"))
        self.tabs.button(1).setText(t("Библиотека"))
        self.library.translate()
        self.queue.translate()
        self.append_song.setVisible(self.audio.song is not None)
        self.append_song.setToolTip(t("Добавить в очередь"))
        self.append_song.setAccessibleName(self.append_song.toolTip())
        self.ui_select.setAccessibleName(t("Язык интерфейса"))
        self.ui_select.setToolTip(t("Язык интерфейса"))
        self.settings.setText(" " + t("Настройки"))
        self.settings.setToolTip(t("Настройки"))
        self.settings.setAccessibleName(t("Настройки"))
        for heading, label in self.headings.items():
            label.setText(t(heading))
        self.format_select.setAccessibleName(t("Формат"))
        self.format_select.setItemText(0, t("Видео · MP4"))
        self.format_select.setItemText(1, t("Караоке · KYO"))
        self.vocals.setVisible(self.is_kyo)
        self.vocals.setText(t("С вокалом"))
        self.vocals.setToolTip(t("Сохранить оригинал для переключения между минусом и вокалом в плеере."))
        self.format_note.show_text(t("Минус, текст и фоны для плеера" if self.is_kyo
                                     else "Видео для любого проигрывателя"))
        if self.is_kyo:
            self.headings["Папка для видео"].setText(t("Папка библиотеки"))
            self.headings["Фон видео"].setText(t("Фон караоке"))
            if self.ui_language == "en":
                self.headings["Язык надписей"].setText(t("Язык таймеров"))
        self.label_select.setAccessibleName(self.headings["Язык надписей"].text())
        for index in range(self.label_select.count()):
            code = self.label_select.itemData(index)
            self.label_select.setItemText(index, t(LANGUAGES[code]))
        self.label_note.show_text(" · ".join(i18n.TIMER_LABELS[self.label_language]))
        self._show_lyrics_source()
        first = self.images[0] if self.images else None
        self.photo_folder.setToolTip(t("Выбрать папку с фотографиями"))
        self.photo_folder.setAccessibleName(self.photo_folder.toolTip())
        self.back_note.show_text(
            f"{self.image_folder.name}  ·  {len(self.images)}" if self.image_folder else
            t("Стандартный фон") if not first else first.name if len(self.images) == 1
            else t("Слайд-шоу из {} фото").format(len(self.images))
        )
        if self.image_folder:
            self.back_note.setToolTip(str(self.image_folder))
        self.background.setText(" " + t("Изменить" if first else "Выбрать фото"))
        self.directory.setText(" " + t("Сменить папку"))
        self.reset_directory.setToolTip(t("Вернуть папку Library" if self.is_kyo else "Сохранять рядом с песней"))
        self.reset_directory.setAccessibleName(self.reset_directory.toolTip())
        self.reset_directory.setVisible(self.library.folder != DEFAULT_FOLDER if self.is_kyo else self.output is not None)
        folder = self.library.folder if self.is_kyo else self.output
        self.out_note.show_text(str(folder) if folder else t("Рядом с песней"))
        self.audio.setAccessibleName(t("Заменить {}").format(self.audio.song.name) if self.audio.song
                                     else t("Выбрать песню"))
        self.audio.update()
        self.stop.setText(t("Отменить"))
        action = ("Играть" if self.result else "В библиотеку") if self.is_kyo else (
            "Открыть видео" if self.result else "Создать караоке")
        if self.queue.tracks and not self.result:
            action = "Запустить очередь"
        self.go.setText(" " + t(action))
        self.reveal.setText(" " + t("Показать в папке"))
        self.download.setToolTip(t("Экспорт"))
        self.download.setAccessibleName(self.download.toolTip())
        self.export_stop.setText(t("Отменить"))
        if self.export_job:
            self.export_progress(self.export_job.percent)
        self.show_status(*self.status)
        if self.worker:
            self.set_progress(self.bar.value())

    def _show_lyrics_source(self):
        self.lyrics_note.show_text(self.lyrics.name if isinstance(self.lyrics, Path) else
                                   self.t("Текст вставлен" if self.lyrics else "Автоматическое распознавание"))
        self.text_button.setText(" " + self.t("Изменить" if self.lyrics else "Добавить текст"))
        self.text_button.setIcon(icon("tune" if self.lyrics else "plus"))

    def refresh(self, *, keep_queue=False):
        self.result = None
        if not keep_queue:
            for track in self.queue.tracks:
                track.result = None
                track.error = ""
        self.status = ("KYO  ·  Плеер  ·  60 кадров/с" if self.is_kyo else
                       "MP4  ·  1920 × 1080  ·  30 кадров/с", None)
        if self.queue.current:
            self.result = self.queue.current.result
            if self.result:
                self.status = ("Караоке готово" if self.is_kyo else "Видео готово", None)
            elif self.queue.current.error:
                self.status = (self.queue.current.error, None)
        self.translate_controls()
        self.cover.setPixmap(preview(self.images[0] if self.images else None))
        self.background.setIcon(icon("tune" if self.images else "plus"))
        self.audio.setToolTip(str(self.audio.song or ""))
        self.go.setIcon(icon("play" if self.result else "library" if self.is_kyo else "film", INK))
        self.go.setEnabled(bool(self.audio.song))
        for widget in self.inputs:
            widget.setEnabled(True)
        self.reveal.setVisible(bool(self.result))
        self.download.setVisible(bool(self.result))
        self.bar.hide()
        self.stop.hide()
        self.go.show()

    def pick_song(self, *, append=False):
        names, _ = QFileDialog.getOpenFileNames(self, self.t("Выберите песни"), "",
                                               file_filter(self.t("Аудио"), AUDIO))
        if names:
            self.select_songs(list(map(Path, names)), append=append)

    def select_songs(self, songs, *, append=False):
        songs = list(dict.fromkeys(songs))
        if len(songs) == 1 and not append and not self.queue.tracks:
            self.select_song(songs[0])
            self.refresh()
            return
        tracks = []
        if append:
            tracks = self.queue.tracks.copy()
            if not tracks and self.audio.song:
                tracks = [Track(self.audio.song, self.lyrics, self.result)]
        known = {track.path: i for i, track in enumerate(tracks)}
        index = len(tracks)
        tracks.extend(Track(song, adjacent_lyrics(song)) for song in songs if song not in known)
        if songs and len(tracks) == index:
            # A song can be dropped again together with a replacement lyrics file.
            index = known[songs[0]]
        self.set_tracks(tracks, index)

    def set_tracks(self, tracks, index=0):
        multi = len(tracks) > 1
        self.queue.replace(tracks if multi else [], index)
        self.sources.setCurrentWidget(self.queue if multi else self.audio)
        if multi:
            self.select_row(index)
        else:
            self.audio.song = tracks[0].path if tracks else None
            self.lyrics = tracks[0].lyrics if tracks else None
            self.refresh()
            if tracks and tracks[0].result:
                self.show_result(tracks[0].result)

    def select_row(self, index):
        if index < 0 or self.worker:
            return
        track = self.queue.tracks[index]
        self.audio.song, self.lyrics = track.path, track.lyrics
        self.refresh(keep_queue=True)

    def remove_song(self):
        index = self.queue.items.currentRow()
        tracks = self.queue.tracks.copy()
        tracks.pop(index)
        self.set_tracks(tracks, min(index, len(tracks) - 1))

    def select_song(self, song):
        if self.audio.song != song and (self.audio.song or not self.lyrics):
            self.lyrics = adjacent_lyrics(song)
        self.audio.song = song

    def change_lyrics(self):
        value = edit_lyrics(self, self.lyrics)
        if value != self.lyrics:
            self.set_lyrics(value)
            self.refresh(keep_queue=True)

    def set_lyrics(self, value):
        self.lyrics = value
        if self.queue.current:
            self.queue.current.lyrics = value
            self.queue.current.result = None
            self.queue.current.error = ""

    def backgrounds(self):
        images = edit_images(self, self.images) if self.images else pick_images(self, self.t)
        if images != self.images:
            self.set_images(images)
            self.refresh()

    def set_images(self, images, folder=None):
        self.images = images
        self.image_folder = folder
        i18n.save_settings(images=[] if folder else list(map(str, images)),
                           image_folder=str(folder) if folder else None)

    def choose_photo_folder(self):
        name = QFileDialog.getExistingDirectory(self, self.t("Выбрать папку с фотографиями"),
                                                str(self.image_folder or Path.home()))
        if name:
            self.use_photo_folder(Path(name))

    def use_photo_folder(self, folder):
        try:
            self.set_images(folder_photos(folder), folder)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, self.t("Не удалось открыть"), self.t(str(exc)))
            return
        self.refresh()

    def set_destination(self, path):
        if self.is_kyo:
            self.set_library(path or DEFAULT_FOLDER)
            return
        self.output = path
        i18n.save_settings(output=str(path) if path else None)
        self.refresh()

    def destination(self):
        if self.is_kyo:
            self.choose_library()
            return
        start = self.output or (self.audio.song.parent if self.audio.song else Path.home())
        name = QFileDialog.getExistingDirectory(self, self.t("Папка для видео"), str(start))
        if name:
            self.set_destination(Path(name))

    def choose_library(self):
        start = self.library.folder if self.library.folder.is_dir() else ROOT
        name = QFileDialog.getExistingDirectory(self, self.t("Папка библиотеки"), str(start))
        if name:
            self.set_library(Path(name))

    def set_library(self, folder):
        self.library.folder = folder
        i18n.save_settings(library=str(folder))
        self.library.scan()
        if self.is_kyo:
            self.refresh()

    def removed_from_library(self, path):
        self.tv.refresh()
        for track in self.queue.tracks:
            if track.result == path:
                track.result = None
        self.queue.translate()
        if self.result == path and not self.worker:
            self.refresh(keep_queue=True)

    def dragEnterEvent(self, event):
        if not self.worker and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.worker:
            return
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if len(paths) == 1 and paths[0].suffix.lower() == ".kyo":
            self.open_path(paths[0])
            event.acceptProposedAction()
            return
        folders = [path for path in paths if path.is_dir()]
        files = [path for path in paths if path not in folders]
        songs = [path for path in files if path.suffix[1:].lower() in AUDIO]
        photos = [path for path in files if path.suffix[1:].lower() in IMAGES]
        texts = [path for path in files if path.suffix.lower() in LYRICS]
        if (len(folders) > 1 or (folders and photos) or len(texts) > 1 or (len(songs) > 1 and texts)
                or len(files) != len(songs) + len(photos) + len(texts)):
            QMessageBox.warning(self, self.t("Выбор файлов"),
                                self.t("Выберите песни и фото или папку с фото. Для очереди положите одноимённые файлы LRC или TXT рядом с песнями."))
            return
        if self.pages.currentWidget() == self.library:
            self.tabs.button(0).click()
            self.format_select.setCurrentIndex(self.format_select.findData("kyo"))
        if songs:
            self.select_songs(songs, append=bool(self.queue.tracks))
        if texts:
            self.set_lyrics(texts[0])
        if folders:
            self.use_photo_folder(folders[0])
        if photos:
            self.set_images(self.images + photos)
        self.refresh(keep_queue=not photos)
        event.acceptProposedAction()

    def configure(self):
        t = self.t
        dialog = QDialog(self, windowTitle=t("Настройки"))
        box = QVBoxLayout(dialog)
        box.setSpacing(13)
        box.setContentsMargins(25, 22, 25, 22)
        combos = []
        for title, options, value in [("Язык песни", LANGUAGES, self.language),
                                      ("Распознавание слов", MODELS, self.model)]:
            box.addWidget(QLabel(t(title), objectName="heading"))
            combo = Selector()
            combo.setAccessibleName(t(title))
            combo.setMaxVisibleItems(len(options))
            for key, label in options.items():
                combo.addItem(t(label), key)
            combo.setCurrentIndex(combo.findData(value))
            if options is MODELS and self.lyrics:
                combo.setDisabled(True)
                combo.setToolTip(t("При добавленном тексте распознавание не требуется."))
            box.addWidget(combo)
            combos.append(combo)
        box.addWidget(QLabel(t("Песня обрабатывается на этом компьютере.\nПри первом запуске загружаются модели."),
                             objectName="muted"))
        box.addWidget(button(t("Доступ с телевизора"), lambda: self.tv.configure(dialog), "tv"))
        box.addWidget(button(t("Готово"), dialog.accept, primary=True))
        accepted = dialog.exec()
        dialog.deleteLater()
        if accepted:
            self.language, self.model = (combo.currentData() for combo in combos)
            i18n.save_settings(song_language=self.language, model=self.model)
            self.refresh()

    def export(self, source):
        if self.export_job:
            return
        kind = choose_export(self, source)
        if not kind:
            return
        video = kind == "video"
        t = self.t
        ext = ".opus" if source.suffix.lower() == ".kyo" else ".wav"
        original = "Opus (*.opus)" if ext == ".opus" else "WAV (*.wav)"
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation))
        stem = source.stem.replace(" (караоке)", "")
        suggested = folder / (source.stem if video else f"{stem} ({t('минус')})")
        title = t("Сохранить видео" if video else "Сохранить минус")
        name, selected = QFileDialog.getSaveFileName(
            self, title, str(suggested), "MP4 (*.mp4)" if video else "MP3 (*.mp3);;" + original,
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not name:
            return
        if video:
            if Path(name).suffix.lower() != ".mp4":
                name += ".mp4"
        elif Path(name).suffix.lower() not in (ext, ".mp3"):
            name += ext if selected == original else ".mp3"
        destination = Path(name)
        overwrite = destination.exists()
        if overwrite and QMessageBox.question(
            self, title, t("Заменить файл «{}»?").format(destination.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.export_timer.stop()
        self.export_bar.setVisible(video)
        self.export_stop.setVisible(video)
        self.export_stop.setEnabled(True)
        self.export_panel.show()
        self.download.setEnabled(False)
        self.library.list.itemDelegate().exporting = True
        self.library.list.viewport().update()
        self.export_job = ExportJob(source, destination, overwrite, video)
        self.export_job.finished.connect(self.export_finished)
        self.export_job.progress.connect(self.export_progress)
        self.export_progress(0)
        self.export_job.start()

    def export_progress(self, percent):
        if not self.export_job:
            return
        if self.export_job.video:
            self.export_bar.setValue(percent)
            self.export_note.show_text(f"MP4  ·  {percent}%   {self.export_job.source.stem}")
        else:
            self.export_note.show_text(self.t("Сохраняю минус…"))

    def cancel_export(self):
        self.export_stop.setEnabled(False)
        self.export_job.requestInterruption()

    def export_finished(self):
        job, self.export_job = self.export_job, None
        if job.video and not job.error and not job.cancelled:
            self.tv.refresh()
        job.deleteLater()
        self.export_stop.hide()
        self.export_bar.hide()
        self.download.setEnabled(True)
        self.library.list.itemDelegate().exporting = False
        self.library.list.viewport().update()
        if self.closing:
            self.export_panel.hide()
            if not self.worker:
                self.close()
        elif job.error:
            self.export_panel.hide()
            QMessageBox.warning(self, self.t("Не удалось сохранить видео" if job.video else "Не удалось сохранить минус"),
                                self.t(job.error))
        else:
            label = self.t("Видео готово" if job.video else "Минус сохранён")
            self.export_note.show_text(self.t("Экспорт отменён") if job.cancelled else label + "  ·  " + str(job.destination))
            self.export_timer.start()

    def open_path(self, path):
        if path.suffix.casefold() == ".kyo" and not path.is_dir():
            from .player import play_song
            play_song(self, path)
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, self.t("Не удалось открыть"), str(path))

    def start(self):
        if self.result:
            self.open_path(self.result)
            return
        if self.queue.tracks:
            self.pending = [i for i, track in enumerate(self.queue.tracks) if not track.result]
            if len(self.pending) > 1:
                self.start_batch(self.pending)
            elif self.pending:
                self.next_song()
        else:
            self.start_song()

    def start_batch(self, indices):
        self.pending = []
        self.failure = self.log = ""
        self.cancelled = False
        self.result = None
        self.temp_files = []
        items = []
        images = [str(self.image_folder)] if self.image_folder else [str(img) for img in self.images]
        for index in indices:
            track = self.queue.tracks[index]
            output = self.library.folder if self.is_kyo else self.output or track.path.parent
            lyrics_path = None
            if isinstance(track.lyrics, Path):
                lyrics_path = str(track.lyrics)
            elif track.lyrics:
                temp = QTemporaryFile(QDir.tempPath() + "/karaoke-XXXXXX.txt")
                data = track.lyrics.encode("utf-8")
                if not temp.open() or temp.write(data) != len(data) or not temp.flush():
                    track.error = temp.errorString()
                    self.temp_files.clear()
                    self._finish_queue(index)
                    return
                temp.close()
                self.temp_files.append(temp)
                lyrics_path = temp.fileName()
            items.append({
                "index": index,
                "source": str(track.path),
                "output_dir": str(output),
                "lyrics": lyrics_path,
                "images": images,
                "language": self.language,
                "model": self.model,
                "label_language": self.label_language,
                "format": self.format_select.currentData(),
                "include_vocals": bool(self.is_kyo and self.vocals.isChecked()),
            })
        manifest = QTemporaryFile(QDir.tempPath() + "/karaoke-batch-XXXXXX.json")
        payload = json.dumps({"items": items}, ensure_ascii=False).encode("utf-8")
        if not manifest.open() or manifest.write(payload) != len(payload) or not manifest.flush():
            self.temp_files.clear()
            self._finish_queue()
            self.show_status(manifest.errorString())
            return
        manifest.close()
        self.temp_files.append(manifest)

        self.batch_mode = True
        self.batch_complete = False
        for index in indices:
            self.queue.tracks[index].error = ""
        first = indices[0]
        self.queue.active = first
        self.queue.active_tracks = {first: (0, "")}
        self.queue.select(first)
        track = self.queue.tracks[first]
        self.audio.song, self.lyrics = track.path, track.lyrics
        self.translate_controls()
        self._launch_worker(["-m", "karaoke", "batch", manifest.fileName(), "--json-progress"])

    def _launch_worker(self, args):
        for widget in self.inputs:
            widget.setEnabled(False)
        self.go.hide()
        self.stop.setEnabled(True)
        self.stop.show()
        self.set_progress(0)
        self.bar.show()
        self.show_status("Подготовка…")
        proc = self.worker = QProcess(self)
        proc.setWorkingDirectory(str(ROOT))
        proc.readyReadStandardOutput.connect(self.read_progress)
        proc.readyReadStandardError.connect(self.read_diagnostics)
        proc.finished.connect(self.finished)
        proc.errorOccurred.connect(self.process_error)
        proc.start(sys.executable, args)

    def next_song(self):
        self.batch_mode = False
        index = self.pending.pop(0)
        self.queue.active = index
        self.queue.active_tracks = {index: (0, "")}
        self.queue.select(index)
        track = self.queue.current
        track.error = ""
        self.result = None
        self.audio.song, self.lyrics = track.path, track.lyrics
        self.translate_controls()
        self.start_song()

    def start_song(self):
        self.failure = self.log = ""
        self.cancelled = False
        output = self.library.folder if self.is_kyo else self.output or self.audio.song.parent
        args = ["-m", "karaoke", "convert", str(self.audio.song), "--output-dir", str(output),
                "--format", self.format_select.currentData(), "--language", self.language,
                "--label-language", self.label_language, "--model", self.model, "--json-progress"]
        if self.is_kyo and self.vocals.isChecked():
            args.append("--include-vocals")
        for image in ([self.image_folder] if self.image_folder else self.images):
            args.extend(["--image", str(image)])
        if isinstance(self.lyrics, Path):
            args.extend(["--lyrics", str(self.lyrics)])
        elif self.lyrics:
            self.temp_text = QTemporaryFile(QDir.tempPath() + "/karaoke-XXXXXX.txt")
            data = self.lyrics.encode("utf-8")
            if (not self.temp_text.open() or self.temp_text.write(data) != len(data)
                    or not self.temp_text.flush()):
                self.failure = self.temp_text.errorString()
                self.temp_text = None
                self.job_done(-1)
                return
            self.temp_text.close()
            args.extend(["--lyrics", self.temp_text.fileName()])
        self._launch_worker(args)

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.failure = self.worker.errorString()
            self.finished(-1)

    def read_diagnostics(self):
        data = bytes(self.worker.readAllStandardError()).decode("utf-8", "replace")
        self.log = (self.log + data)[-1600:]

    def _batch_event(self, row, event):
        if not 0 <= row < len(self.queue.tracks):
            return
        track = self.queue.tracks[row]
        active = self.queue.active_tracks
        if "result" in event or "error" in event:
            if "result" in event:
                track.result, track.error = Path(event["result"]), ""
                # Individual files are published even if a later row fails or is cancelled.
                self.tv.refresh()
            else:
                track.error = event["error"]
            active.pop(row, None)
        elif "progress" in event and not self.cancelled:
            active[row] = (int(event["progress"]), event["message"])
        else:
            return
        self.queue.update_item(row, track)
        if self.cancelled or not active:
            self.set_progress(self.bar.value())
            return
        # Keep the older song in focus while the next one runs on the GPU.
        # On completion, restore the other song's last update immediately.
        current = min(active)
        if self.queue.active != current:
            self.queue.active = current
            self.queue.select(current)
            track = self.queue.tracks[current]
            self.audio.song, self.lyrics = track.path, track.lyrics
            self._show_lyrics_source()
        value, message = active[current]
        self.show_status(message or "Подготовка…", value)
        self.set_progress(value)

    def read_progress(self):
        while self.worker.canReadLine():
            line = bytes(self.worker.readLine()).decode("utf-8", "replace").strip()
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                self.log = (self.log + "\n" + line)[-1600:]
                continue
            if not isinstance(event, dict):
                continue
            if self.batch_mode and event.get("batch_done") is True:
                self.batch_complete = True
                continue
            if self.batch_mode and "index" in event:
                self._batch_event(int(event["index"]), event)
                continue
            if "result" in event:
                self.result = Path(event["result"])
            elif "error" in event:
                self.failure = event["error"]
            elif "progress" in event and not self.cancelled:
                value = int(event["progress"])
                if self.queue.active is not None:
                    self.queue.active_tracks[self.queue.active] = (value, event["message"])
                    self.queue.update_item(self.queue.active, self.queue.current)
                self.show_status(event["message"], value)
                self.set_progress(value)

    def set_progress(self, value):
        self.bar.setValue(value)
        total = value
        if self.queue.active is not None:
            total = self.queue.overall_percent()
            self.queue.overall.setValue(total)
            self.queue.update_title()
        self.setWindowTitle(f"{total}%  ·  {self.audio.song.stem}  ·  {APP_NAME}")
        self.tabs.button(0).setText(self.t("Создать") + f"  {total}%")

    def cancel(self):
        self.cancelled = True
        self.stop.setEnabled(False)
        self.show_status("Остановка…")
        self.worker.write(b"cancel\n")

    def finished(self, code):
        self.read_progress()
        self.worker.deleteLater()
        self.worker = None
        self.temp_text = None
        self.temp_files.clear()
        self.job_done(code)

    def _finish_queue(self, first=None):
        self.pending.clear()
        self.queue.active_tracks.clear()
        self.queue.active = None
        if first is None:
            first = next((i for i, song in enumerate(self.queue.tracks) if not song.result), 0)
        self.queue.select(first)
        self.select_row(first)
        if self.cancelled:
            self.show_status("Создание отменено")
        if self.is_kyo and self.library.isVisible():
            self.library.scan()

    def job_done(self, code):
        if not self.batch_mode and code == 0 and self.result:
            self.tv.refresh()
        # A connected TV can make the user reconsider closing after cancellation.
        if self.closing and self.close():
            return
        result = self.result
        error = self.failure or self.log.strip() or self.t("Код завершения {}").format(code)
        if self.batch_mode:
            self.batch_mode = False
            self._finish_queue()
            # A completed batch can exit with code 1 for individual track
            # errors. A process failure belongs to the queue as a whole.
            if not self.cancelled and (self.failure or (code != 0 and not self.batch_complete)):
                self.show_status(error)
            return
        if self.queue.active is not None:
            track = self.queue.current
            self.queue.active_tracks.pop(self.queue.active, None)
            if code == 0 and result:
                track.result = result
            elif not self.cancelled:
                track.error = error
            if self.pending and not self.cancelled:
                self.next_song()
                return
            self._finish_queue()
            return
        self.refresh()
        if code == 0 and result:
            self.show_result(result)
        elif self.cancelled:
            self.show_status("Создание отменено")
        else:
            QMessageBox.warning(self, self.t("Не удалось создать караоке" if self.is_kyo else "Не удалось создать видео"),
                                self.t(error))

    def show_result(self, result):
        self.result = result
        self.show_status("Караоке готово" if self.is_kyo else "Видео готово")
        if self.is_kyo and self.library.isVisible():
            self.library.scan()
        self.reveal.show()
        self.download.show()
        self.go.setIcon(icon("play", INK))
        self.go.setText(" " + self.t("Играть" if self.is_kyo else "Открыть видео"))

    def closeEvent(self, event):
        if not self.worker:
            if self.export_job:
                self.closing = True
                if self.export_job.video:
                    self.cancel_export()
                event.ignore()
                return
            if self.tv.server and self.tv.server.has_clients() and QMessageBox.question(
                    self, self.t("Доступ с телевизора"),
                    self.t("Телевизоры потеряют доступ к библиотеке. Закрыть приложение?"),
            ) != QMessageBox.StandardButton.Yes:
                self.closing = False
                event.ignore()
                return
            self.tv.close()
            QApplication.removeTranslator(self.qt_translator)
            return
        event.ignore()
        if self.cancelled or QMessageBox.question(
            self, self.t("Создание караоке"), self.t("Остановить обработку и закрыть окно?"),
        ) == QMessageBox.StandardButton.Yes:
            self.closing = True
            if self.worker and not self.cancelled:
                self.cancel()
            elif not self.worker:
                self.close()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationDisplayName(APP_NAME)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(icon("wave", INK))
    window = Window()
    app.installEventFilter(window)
    window.show()
    return app.exec()
