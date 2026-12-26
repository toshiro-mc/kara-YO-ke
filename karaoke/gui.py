"""Local desktop front end. The converter runs in a separate process."""

from __future__ import annotations

import json
import math
from pathlib import Path
import sys

from PySide6.QtCore import (
    QDir, QLibraryInfo, QProcess, QRectF, QSize, Qt, QTemporaryFile, QTranslator, QUrl,
)
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QIcon, QImage, QImageReader, QLinearGradient,
    QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from . import i18n
from .render import default_background

ROOT = Path(__file__).resolve().parents[1]
AUDIO = "mp3 wav flac m4a ogg opus aac wma".split()
IMAGES = "png jpg jpeg webp bmp".split()
MINT = "#68f6cc"
INK = "#06231c"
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
QComboBox:disabled { color: #9399a8; }
QComboBox#uiLanguage { font-size: 13px; padding: 5px 9px; }
QComboBox::drop-down { width: 22px; border: 0; }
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
QProgressBar { background: #292d3a; border: none; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: #68f6cc; border-radius: 3px; }
QComboBox QAbstractItemView, QListWidget, QPlainTextEdit {
    background: #191c25; border: 1px solid #363b49; padding: 4px;
    selection-background-color: #334054; selection-color: white;
}
QListWidget::item { padding: 6px; }
"""

PATHS = {
    "wave": "M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4",
    "tune": "M3 7h3m5 0h10M3 17h10m5 0h3M6 7a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0M13 17a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0",
    "folder": "M4 5h5l2 2h9q2 0 2 2v9q0 2-2 2H4q-2 0-2-2V7q0-2 2-2zM2 10h20",
    "reset": "M3 4v6h6M3 10a9 9 0 1 1 2 8",
    "plus": "M5 12h14M12 5v14",
    "down": "M6 9l6 6 6-6",
    "film": "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2zM3 9h18M10 4l3 5M5 4l3 5M15 4l3 5",
    "play": "M6 4l13 8-13 8z",
}


def icon(name: str, color: str = "#e7ecfa") -> QIcon:
    logo = name == "wave"
    bg = f'<rect width="24" height="24" rx="7" fill="{MINT}"/>' if logo else ""
    scale = "translate(3 3) scale(.75)" if logo else ""
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" viewBox="0 0 24 24">
        {bg}<path d="{PATHS[name]}" transform="{scale}" stroke="{color}" stroke-width="2"
        stroke-linejoin="round" stroke-linecap="round" fill="none"/></svg>"""
    image = QPixmap()
    image.loadFromData(svg.encode(), "SVG")
    return QIcon(image)


def button(text, callback, symbol=None, primary=False):
    btn = QPushButton(text)
    if symbol:
        btn.setIcon(icon(symbol, INK if primary else "#e7ecfa"))
        btn.setIconSize(QSize(19, 19))
        btn.setText(" " + text)
    if primary:
        btn.setObjectName("primary")
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.clicked.connect(callback)
    return btn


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

            label(self.song.stem if self.song else self.t("Перетащите песню сюда"), -43, 23, True, "#f5f6fe")
            label(self.song.suffix[1:].upper() if self.song else self.t("MP3, WAV, FLAC, M4A и другие форматы"),
                  -12, 14, False, "#acb4c9")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#91ffdf" if active else MINT) if not self.song else QColor("#343a4b"))
            p.drawRoundedRect(QRectF(w / 2 - 82, h / 2 + 21, 164, 41), 10, 10)
            label(self.t("Заменить файл" if self.song else "Выбрать файл"), 41, 15, True,
                  "#fff" if self.song else INK)


class ShortLabel(QLabel):
    def __init__(self):
        super().__init__(objectName="muted")
        self.full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def show_text(self, text):
        self.full = text
        self.setToolTip(text)
        self.setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, self.width()))

    def resizeEvent(self, event):
        self.setText(self.fontMetrics().elidedText(self.full, Qt.TextElideMode.ElideMiddle, self.width()))


def adjacent_lyrics(song: Path) -> Path | None:
    """Avoid applying a shared lyrics.txt to the wrong song in an album."""
    same = song.with_suffix(".txt")
    if same.is_file():
        return same
    fallback = song.with_name("lyrics.txt")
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
        name, _ = QFileDialog.getOpenFileName(dialog, t("Текст песни"), "", t("Текст (*.txt)"))
        if name:
            load(Path(name))

    if isinstance(lyrics, Path):
        load(lyrics)
    elif lyrics:
        editor.setPlainText(lyrics)
    row = QHBoxLayout()
    row.addWidget(button(t("Открыть TXT"), choose, "folder"))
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
    actions.addStretch()
    actions.addWidget(button(t("Готово"), dialog.accept, primary=True))
    box.addLayout(actions)
    accepted = dialog.exec()
    dialog.deleteLater()
    if accepted:
        return [Path(items.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(items.count())]
    return paths


class Window(QWidget):
    def __init__(self):
        super().__init__(objectName="main")
        self.resize(772, 644)
        self.setMinimumWidth(615)
        self.setAcceptDrops(True)
        preferences = i18n.load_settings()
        photos = preferences.get("images")
        self.images = [p for item in photos if (p := saved_path(item))] if isinstance(photos, list) else []
        self.lyrics: str | Path | None = None
        self.temp_text = None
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
        self.closing = False

        box = QVBoxLayout(self)
        box.setContentsMargins(32, 20, 32, 20)
        box.setSpacing(0)
        head = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(icon("wave", INK).pixmap(38, 38))
        head.addWidget(logo)
        head.addSpacing(12)
        self.title = QLabel(objectName="title")
        head.addWidget(self.title)
        head.addStretch()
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
        self.audio = AudioButton(self.t)
        self.audio.clicked.connect(self.pick_song)
        box.addWidget(self.audio, 1)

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
        self.cover = QLabel()
        self.back_note = ShortLabel()
        self.directory = button("", self.destination, "folder")
        self.reset_directory = button("", lambda: self.set_destination(None))
        self.reset_directory.setIcon(icon("reset"))
        self.reset_directory.setFixedWidth(44)
        self.out_note = ShortLabel()
        self.inputs = (self.settings, self.audio, self.text_button, self.label_select,
                       self.background, self.directory, self.reset_directory)
        self.headings = {}
        for heading, detail, action in (
            ("Текст песни", self.lyrics_note, self.text_button),
            ("Язык надписей", self.label_note, self.label_select),
            ("Фон видео", self.back_note, self.background),
            ("Папка для видео", self.out_note, self.directory),
        ):
            row = QHBoxLayout()
            row.setContentsMargins(0, 10, 0, 10)
            row.setSpacing(18)
            action.setMinimumWidth(178)
            info = QVBoxLayout()
            info.setSpacing(3)
            self.headings[heading] = QLabel(objectName="heading")
            info.addWidget(self.headings[heading])
            info.addWidget(detail)
            row.addLayout(info, 1)
            if detail is self.back_note:
                row.addWidget(self.cover)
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

    @property
    def label_language(self):
        return self.label_select.currentData()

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
        self.note.show_text(prefix + self.t(message))
        if self.result:
            self.note.setToolTip(str(self.result))

    def translate_controls(self):
        # A language switch must never reset a conversion or its result.
        t = self.t
        self.setWindowTitle(t("Караоке"))
        self.title.setText(self.windowTitle())
        self.ui_select.setAccessibleName(t("Язык интерфейса"))
        self.ui_select.setToolTip(t("Язык интерфейса"))
        self.settings.setText(" " + t("Настройки"))
        for heading, label in self.headings.items():
            label.setText(t(heading))
        self.label_select.setAccessibleName(t("Язык надписей"))
        for index in range(self.label_select.count()):
            code = self.label_select.itemData(index)
            self.label_select.setItemText(index, t(LANGUAGES[code]))
        self.label_note.show_text(" · ".join(i18n.TIMER_LABELS[self.label_language]))
        self.lyrics_note.show_text(self.lyrics.name if isinstance(self.lyrics, Path) else
                                   t("Текст вставлен" if self.lyrics else "Автоматическое распознавание"))
        self.text_button.setText(" " + t("Изменить" if self.lyrics else "Добавить текст"))
        first = self.images[0] if self.images else None
        self.back_note.show_text(
            t("Стандартный фон") if not first else first.name if len(self.images) == 1
            else t("Слайд-шоу из {} фото").format(len(self.images))
        )
        self.background.setText(" " + t("Изменить" if first else "Выбрать фото"))
        self.directory.setText(" " + t("Сменить папку"))
        self.reset_directory.setToolTip(t("Сохранять рядом с песней"))
        self.reset_directory.setAccessibleName(self.reset_directory.toolTip())
        self.reset_directory.setVisible(self.output is not None)
        self.out_note.show_text(str(self.output) if self.output else t("Рядом с песней"))
        self.audio.setAccessibleName(t("Заменить {}").format(self.audio.song.name) if self.audio.song
                                     else t("Выбрать песню"))
        self.audio.update()
        self.stop.setText(t("Отменить"))
        self.go.setText(" " + t("Открыть видео" if self.result else "Создать караоке"))
        self.reveal.setText(" " + t("Показать в папке"))
        self.show_status(*self.status)

    def refresh(self):
        self.result = None
        self.status = ("MP4  ·  1920 × 1080  ·  30 кадров/с", None)
        self.translate_controls()
        self.text_button.setIcon(icon("tune" if self.lyrics else "plus"))
        self.cover.setPixmap(preview(self.images[0] if self.images else None))
        self.background.setIcon(icon("tune" if self.images else "plus"))
        self.audio.setToolTip(str(self.audio.song or ""))
        self.go.setIcon(icon("film", INK))
        self.go.setEnabled(bool(self.audio.song))
        for widget in self.inputs:
            widget.setEnabled(True)
        self.reveal.hide()
        self.bar.hide()
        self.stop.hide()
        self.go.show()

    def pick_song(self):
        name, _ = QFileDialog.getOpenFileName(self, self.t("Выберите песню"), "",
                                              file_filter(self.t("Аудио"), AUDIO))
        if name:
            self.select_song(Path(name))
            self.refresh()

    def select_song(self, song):
        if self.audio.song != song and (self.audio.song or not self.lyrics):
            self.lyrics = adjacent_lyrics(song)
        self.audio.song = song

    def change_lyrics(self):
        self.lyrics = edit_lyrics(self, self.lyrics)
        self.refresh()

    def backgrounds(self):
        images = edit_images(self, self.images) if self.images else pick_images(self, self.t)
        if images != self.images:
            self.set_images(images)
            self.refresh()

    def set_images(self, images):
        self.images = images
        i18n.save_settings(images=list(map(str, images)))

    def set_destination(self, path):
        self.output = path
        i18n.save_settings(output=str(path) if path else None)
        self.refresh()

    def destination(self):
        start = self.output or (self.audio.song.parent if self.audio.song else Path.home())
        name = QFileDialog.getExistingDirectory(self, self.t("Папка для видео"), str(start))
        if name:
            self.set_destination(Path(name))

    def dragEnterEvent(self, event):
        if not self.worker and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.worker:
            return
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        songs = [path for path in paths if path.suffix[1:].lower() in AUDIO]
        photos = [path for path in paths if path.suffix[1:].lower() in IMAGES]
        texts = [path for path in paths if path.suffix.lower() == ".txt"]
        if len(songs) > 1 or len(texts) > 1 or len(paths) != len(songs) + len(photos) + len(texts):
            QMessageBox.warning(self, self.t("Выбор файлов"),
                                self.t("Можно выбрать одну песню, один TXT и несколько фото."))
            return
        if songs:
            self.select_song(songs[0])
        if texts:
            self.lyrics = texts[0]
        if photos:
            self.set_images(self.images + photos)
        self.refresh()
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
        box.addWidget(button(t("Готово"), dialog.accept, primary=True))
        accepted = dialog.exec()
        dialog.deleteLater()
        if accepted:
            self.language, self.model = (combo.currentData() for combo in combos)
            i18n.save_settings(song_language=self.language, model=self.model)
            self.refresh()

    def open_path(self, path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, self.t("Не удалось открыть"), str(path))

    def start(self):
        if self.result:
            self.open_path(self.result)
            return
        args = ["-m", "karaoke", "convert", str(self.audio.song), "--output-dir",
                str(self.output or self.audio.song.parent), "--language", self.language,
                "--label-language", self.label_language, "--model", self.model, "--json-progress"]
        for image in self.images:
            args.extend(["--image", str(image)])
        if isinstance(self.lyrics, Path):
            args.extend(["--lyrics", str(self.lyrics)])
        elif self.lyrics:
            self.temp_text = QTemporaryFile(QDir.tempPath() + "/karaoke-XXXXXX.txt")
            data = self.lyrics.encode("utf-8")
            if (not self.temp_text.open() or self.temp_text.write(data) != len(data)
                    or not self.temp_text.flush()):
                QMessageBox.warning(self, self.t("Не удалось сохранить текст"), self.temp_text.errorString())
                self.temp_text = None
                return
            self.temp_text.close()
            args.extend(["--lyrics", self.temp_text.fileName()])
        self.failure = self.log = ""
        self.cancelled = False
        for widget in self.inputs:
            widget.setEnabled(False)
        self.go.hide()
        self.stop.setEnabled(True)
        self.stop.show()
        self.bar.setValue(0)
        self.bar.show()
        self.show_status("Подготовка…")
        proc = self.worker = QProcess(self)
        proc.setWorkingDirectory(str(ROOT))
        proc.readyReadStandardOutput.connect(self.read_progress)
        proc.readyReadStandardError.connect(self.read_diagnostics)
        proc.finished.connect(self.finished)
        proc.errorOccurred.connect(self.process_error)
        proc.start(sys.executable, args)

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.failure = self.worker.errorString()
            self.finished(-1)

    def read_diagnostics(self):
        data = bytes(self.worker.readAllStandardError()).decode("utf-8", "replace")
        self.log = (self.log + data)[-1600:]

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
            if "result" in event:
                self.result = Path(event["result"])
            elif "error" in event:
                self.failure = event["error"]
            elif "progress" in event and not self.cancelled:
                value = int(event["progress"])
                self.show_status(event["message"], value)
                self.bar.setValue(value)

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
        if self.closing:
            self.close()
            return
        result = self.result
        self.refresh()
        if code == 0 and result:
            self.result = result
            self.show_status("Видео готово")
            self.reveal.show()
            self.go.setIcon(icon("play", INK))
            self.go.setText(" " + self.t("Открыть видео"))
        elif self.cancelled:
            self.show_status("Создание отменено")
        else:
            QMessageBox.warning(self, self.t("Не удалось создать видео"),
                                self.t(self.failure) or self.log.strip() or self.t("Код завершения {}").format(code))

    def closeEvent(self, event):
        if not self.worker:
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
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(icon("wave", INK))
    window = Window()
    window.show()
    return app.exec()
