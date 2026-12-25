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
    "plus": "M5 12h14M12 5v14",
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


def pick_images(parent):
    names, _ = QFileDialog.getOpenFileNames(
        parent, "Выберите фоны", "", file_filter("Изображения", IMAGES),
    )
    return list(map(Path, names))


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


class AudioButton(QPushButton):
    """Keyboard-accessible file chooser with decorative waveforms."""

    def __init__(self):
        super().__init__()
        self.song = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(150)
        self.setAccessibleName("Выбрать песню")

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

            label(self.song.stem if self.song else "Перетащите песню сюда", -43, 23, True, "#f5f6fe")
            label(self.song.suffix[1:].upper() if self.song else "MP3, WAV, FLAC, M4A и другие форматы",
                  -12, 14, False, "#acb4c9")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#91ffdf" if active else MINT) if not self.song else QColor("#343a4b"))
            p.drawRoundedRect(QRectF(w / 2 - 82, h / 2 + 21, 164, 41), 10, 10)
            label("Заменить файл" if self.song else "Выбрать файл", 41, 15, True, "#fff" if self.song else INK)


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

    dialog = QDialog(parent, windowTitle="Текст песни")
    dialog.resize(560, 480)
    box = QVBoxLayout(dialog)
    box.setContentsMargins(22, 22, 22, 22)
    box.setSpacing(14)
    box.addWidget(QLabel("Вставьте текст целиком. Повторите припевы в порядке исполнения.",
                         objectName="muted"))
    editor = QPlainTextEdit()
    editor.setPlaceholderText("Оставьте поле пустым для автоматического распознавания.")
    box.addWidget(editor)
    path = None

    def load(file):
        nonlocal path
        try:
            text = read_text(file)
        except (OSError, UnicodeError) as e:
            QMessageBox.warning(dialog, "Не удалось прочитать текст", str(e))
            return
        path = file
        editor.setPlainText(text)

    def choose():
        name, _ = QFileDialog.getOpenFileName(dialog, "Текст песни", "", "Текст (*.txt)")
        if name:
            load(Path(name))

    if isinstance(lyrics, Path):
        load(lyrics)
    elif lyrics:
        editor.setPlainText(lyrics)
    row = QHBoxLayout()
    row.addWidget(button("Открыть TXT", choose, "folder"))
    row.addWidget(button("Очистить", editor.clear))
    row.addStretch()
    row.addWidget(button("Готово", dialog.accept, primary=True))
    box.addLayout(row)
    accepted = dialog.exec()
    dialog.deleteLater()
    if not accepted:
        return lyrics
    if not editor.toPlainText().strip():
        return None
    return path if path and not editor.document().isModified() else editor.toPlainText()


def edit_images(parent, paths):
    dialog = QDialog(parent, windowTitle="Фон видео")
    dialog.resize(510, 420)
    box = QVBoxLayout(dialog)
    box.setContentsMargins(22, 22, 22, 22)
    box.setSpacing(16)
    box.addWidget(QLabel("Для смены порядка перетащите изображения.", objectName="muted"))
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
    actions.addWidget(button("Добавить", lambda: append(pick_images(dialog)), "plus"))
    actions.addWidget(button("Убрать", lambda: items.takeItem(items.currentRow())))
    actions.addStretch()
    actions.addWidget(button("Готово", dialog.accept, primary=True))
    box.addLayout(actions)
    accepted = dialog.exec()
    dialog.deleteLater()
    if accepted:
        return [Path(items.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(items.count())]
    return paths


class Window(QWidget):
    def __init__(self):
        super().__init__(objectName="main", windowTitle="Караоке")
        self.resize(772, 630)
        self.setMinimumSize(615, 572)
        self.setAcceptDrops(True)
        self.images: list[Path] = []
        self.lyrics: str | Path | None = None
        self.temp_text = None
        self.output = None
        self.language, self.model = "auto", "turbo"
        self.worker = self.result = None
        self.closing = False

        box = QVBoxLayout(self)
        box.setContentsMargins(32, 24, 32, 25)
        box.setSpacing(0)
        head = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(icon("wave", INK).pixmap(38, 38))
        head.addWidget(logo)
        head.addSpacing(12)
        head.addWidget(QLabel("Караоке", objectName="title"))
        head.addStretch()
        self.settings = button("Настройки", self.configure, "tune")
        head.addWidget(self.settings)
        box.addLayout(head)
        box.addSpacing(25)
        self.audio = AudioButton()
        self.audio.clicked.connect(self.pick_song)
        box.addWidget(self.audio, 1)

        self.text_button = button("Добавить текст", self.change_lyrics, "plus")
        self.lyrics_note = ShortLabel()
        self.background = button("Выбрать фото", self.backgrounds, "plus")
        self.cover = QLabel()
        self.back_note = ShortLabel()
        self.directory = button("Изменить", self.destination, "folder")
        self.out_note = ShortLabel()
        for heading, detail, action in (
            ("Текст песни", self.lyrics_note, self.text_button),
            ("Фон видео", self.back_note, self.background),
            ("Папка для видео", self.out_note, self.directory),
        ):
            row = QHBoxLayout()
            row.setContentsMargins(0, 15, 0, 15)
            row.setSpacing(18)
            action.setMinimumWidth(166)
            info = QVBoxLayout()
            info.setSpacing(3)
            info.addWidget(QLabel(heading, objectName="heading"))
            info.addWidget(detail)
            row.addLayout(info, 1)
            if detail is self.back_note:
                row.addWidget(self.cover)
            row.addWidget(action)
            box.addLayout(row)
            box.addWidget(line())

        box.addSpacing(24)
        foot = QHBoxLayout()
        foot.setSpacing(14)
        status = QVBoxLayout()
        self.note = ShortLabel()
        self.bar = QProgressBar(textVisible=False)
        status.addWidget(self.note)
        status.addWidget(self.bar)
        foot.addLayout(status, 1)
        self.reveal = button("Показать в папке", lambda: self.open_path(self.result.parent), "folder")
        foot.addWidget(self.reveal)
        self.go = button("Создать караоке", self.start, "film", primary=True)
        self.stop = button("Отменить", self.cancel)
        foot.addWidget(self.go)
        foot.addWidget(self.stop)
        box.addLayout(foot)
        self.refresh()

    def refresh(self):
        self.result = None
        self.lyrics_note.show_text(self.lyrics.name if isinstance(self.lyrics, Path) else
                                   "Текст вставлен" if self.lyrics else "Автоматическое распознавание")
        self.text_button.setText(" Изменить" if self.lyrics else " Добавить текст")
        self.text_button.setIcon(icon("tune" if self.lyrics else "plus"))
        first = self.images[0] if self.images else None
        self.cover.setPixmap(preview(first))
        self.back_note.show_text(
            "Стандартный фон" if not first else first.name if len(self.images) == 1
            else f"Слайд-шоу из {len(self.images)} фото"
        )
        self.background.setText(" Изменить" if first else " Выбрать фото")
        self.background.setIcon(icon("tune" if first else "plus"))
        self.out_note.show_text(str(self.output) if self.output else "Рядом с песней")
        self.audio.setToolTip(str(self.audio.song or ""))
        self.audio.setAccessibleName(f"Заменить {self.audio.song.name}" if self.audio.song else "Выбрать песню")
        self.audio.update()
        self.note.show_text("MP4  ·  1920 × 1080  ·  30 кадров/с")
        self.go.setText(" Создать караоке")
        self.go.setIcon(icon("film", INK))
        self.go.setEnabled(bool(self.audio.song))
        for widget in (self.settings, self.audio, self.text_button, self.background, self.directory):
            widget.setEnabled(True)
        self.reveal.hide()
        self.bar.hide()
        self.stop.hide()
        self.go.show()

    def pick_song(self):
        name, _ = QFileDialog.getOpenFileName(self, "Выберите песню", "", file_filter("Аудио", AUDIO))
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
        self.images = edit_images(self, self.images) if self.images else pick_images(self)
        self.refresh()

    def destination(self):
        start = self.output or (self.audio.song.parent if self.audio.song else Path.home())
        name = QFileDialog.getExistingDirectory(self, "Папка для видео", str(start))
        if name:
            self.output = Path(name)
            self.refresh()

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
            QMessageBox.warning(self, "Выбор файлов", "Можно выбрать одну песню, один TXT и несколько фото.")
            return
        if songs:
            self.select_song(songs[0])
        if texts:
            self.lyrics = texts[0]
        self.images.extend(photos)
        self.refresh()
        event.acceptProposedAction()

    def configure(self):
        dialog = QDialog(self, windowTitle="Настройки")
        box = QVBoxLayout(dialog)
        box.setSpacing(13)
        box.setContentsMargins(25, 22, 25, 22)
        combos = []
        for title, options, value in [("Язык песни", LANGUAGES, self.language),
                                      ("Распознавание слов", MODELS, self.model)]:
            box.addWidget(QLabel(title, objectName="heading"))
            combo = QComboBox()
            for key, label in options.items():
                combo.addItem(label, key)
            combo.setCurrentText(options[value])
            if options is MODELS and self.lyrics:
                combo.setDisabled(True)
                combo.setToolTip("При добавленном тексте распознавание не требуется.")
            box.addWidget(combo)
            combos.append(combo)
        box.addWidget(QLabel("Песня обрабатывается на этом компьютере.\nПри первом запуске загружаются модели.",
                             objectName="muted"))
        box.addWidget(button("Готово", dialog.accept, primary=True))
        accepted = dialog.exec()
        dialog.deleteLater()
        if accepted:
            self.language, self.model = (combo.currentData() for combo in combos)
            self.refresh()

    def open_path(self, path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, "Не удалось открыть", str(path))

    def start(self):
        if self.result:
            self.open_path(self.result)
            return
        args = ["-m", "karaoke", "convert", str(self.audio.song), "--output-dir",
                str(self.output or self.audio.song.parent), "--language", self.language,
                "--model", self.model, "--json-progress"]
        for image in self.images:
            args.extend(["--image", str(image)])
        if isinstance(self.lyrics, Path):
            args.extend(["--lyrics", str(self.lyrics)])
        elif self.lyrics:
            self.temp_text = QTemporaryFile(QDir.tempPath() + "/karaoke-XXXXXX.txt")
            data = self.lyrics.encode("utf-8")
            if (not self.temp_text.open() or self.temp_text.write(data) != len(data)
                    or not self.temp_text.flush()):
                QMessageBox.warning(self, "Не удалось сохранить текст", self.temp_text.errorString())
                self.temp_text = None
                return
            self.temp_text.close()
            args.extend(["--lyrics", self.temp_text.fileName()])
        self.failure = self.log = ""
        self.cancelled = False
        for widget in (self.settings, self.audio, self.text_button, self.background, self.directory):
            widget.setEnabled(False)
        self.go.hide()
        self.stop.setEnabled(True)
        self.stop.show()
        self.bar.setValue(0)
        self.bar.show()
        self.note.show_text("Подготовка…")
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
                self.note.show_text(f"{value}%   {event['message']}")
                self.bar.setValue(value)

    def cancel(self):
        self.cancelled = True
        self.stop.setEnabled(False)
        self.note.show_text("Остановка…")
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
            self.note.show_text("Видео готово")
            self.note.setToolTip(str(result))
            self.reveal.show()
            self.go.setIcon(icon("play", INK))
            self.go.setText(" Открыть видео")
        elif self.cancelled:
            self.note.show_text("Создание отменено")
        else:
            QMessageBox.warning(self, "Не удалось создать видео",
                                self.failure or self.log.strip() or f"Код завершения {code}")

    def closeEvent(self, event):
        if not self.worker:
            return
        event.ignore()
        if self.cancelled or QMessageBox.question(
            self, "Создание караоке", "Остановить обработку и закрыть окно?",
        ) == QMessageBox.StandardButton.Yes:
            self.closing = True
            if self.worker and not self.cancelled:
                self.cancel()
            elif not self.worker:
                self.close()


def main() -> int:
    app = QApplication(sys.argv)
    translator = QTranslator(app)
    if translator.load("qtbase_ru", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(icon("wave", INK))
    window = Window()
    window.show()
    return app.exec()
