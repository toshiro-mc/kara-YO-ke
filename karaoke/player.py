"""Fullscreen playback of a local KYO file, with an audio-driven lyric clock."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSlider,
    QVBoxLayout, QWidget,
)

from .library import clock
from .package import ORIGINAL, unpack
from .playback import AudioPlayer, VOCAL_FULL, VOCAL_STEP
from .stage import Stage
from .widgets import INK, button, icon

FPS = 60

CONTROLS = """
QFrame#controls { background: #10141e; border: 1px solid #394457; border-radius: 17px; }
QFrame#controls QLabel { color: #b7c1d4; font-size: 13px; font-weight: 600; }
QFrame#controls QLabel:disabled { color: #5d677a; }
QFrame#controls QLabel#value { color: #f3f5fc; font-size: 16px; }
QFrame#controls QLabel#value:disabled { color: #6c778c; }
QFrame#controls QPushButton { padding: 0; border-radius: 8px; }
QFrame#controls QPushButton#primary { border-radius: 22px; }
QFrame#controls QPushButton#vocals { font-size: 14px; font-weight: 600; }
QFrame#controls QPushButton#vocals:checked { color: #06231c; background: #68f6cc; border-color: #68f6cc; }
QFrame#controls QPushButton#vocals:checked:hover { background: #98ffe4; }
QSlider { min-height: 18px; }
QSlider::groove:horizontal { height: 5px; background: #404b61; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #68f6cc; border-radius: 2px; }
QSlider::handle:horizontal { background: #68f6cc; width: 13px; margin: -4px 0; border-radius: 6px; }
"""


def _ensure_player_fonts():
    # Qt's offscreen plugin on Windows may start with an empty font database.
    windows = os.environ.get("WINDIR")
    if windows and not QFontDatabase.hasFamily("Segoe UI"):
        for name in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf"):
            QFontDatabase.addApplicationFont(str(Path(windows) / "Fonts" / name))


class Scrubber(QSlider):
    """Preview while dragging. Only restart the decoder once on release."""

    def __init__(self, total):
        super().__init__(Qt.Orientation.Horizontal)
        self.setRange(0, total)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def move_handle(self, event):
        fraction = (event.position().x() - 6.5) / max(1, self.width() - 13)
        self.setValue(round(self.maximum() * fraction))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.move_handle(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.move_handle(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.move_handle(event)
            self.setSliderDown(False)

    def wheelEvent(self, event):
        event.ignore()


class Adjustment(QWidget):
    changed = Signal()

    def __init__(self, label, tip, lower, upper, default, *, step=1, formatter=None):
        super().__init__()
        self.lower, self.upper = lower, upper
        self.default = default
        self.formatter = formatter or (lambda value: f"{value:+d}" if value else "0")
        self.setToolTip(tip)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(3)
        box.addWidget(QLabel(label, alignment=Qt.AlignmentFlag.AlignCenter))
        row = QHBoxLayout()
        row.setSpacing(2)
        self.minus = button("", lambda: self.set_value(self.value - step), "minus")
        self.plus = button("", lambda: self.set_value(self.value + step), "plus")
        self.label = QLabel(objectName="value", alignment=Qt.AlignmentFlag.AlignCenter)
        self.label.setMinimumWidth(56)
        for btn, sign in ((self.minus, "−"), (self.plus, "+")):
            btn.setFixedSize(30, 30)
            btn.setAccessibleName(label + " " + sign)
        row.addWidget(self.minus)
        row.addWidget(self.label, 1)
        row.addWidget(self.plus)
        box.addLayout(row)
        self.set_value(default)

    def set_value(self, value, *, notify=True):
        self.value = max(self.lower, min(self.upper, value))
        self.minus.setEnabled(self.value > self.lower)
        self.plus.setEnabled(self.value < self.upper)
        self.label.setText(self.formatter(self.value))
        if notify:
            self.changed.emit()


def _mark_fullscreen(hwnd: int, enabled: bool) -> bool:
    """Tell Explorer about this window only. The shell handles Alt+Tab itself."""
    import ctypes as c
    from uuid import UUID

    # ITaskbarList2 from ShObjIdl_core.h. Qt's Windows platform plugin
    # already initializes COM on the GUI thread.
    clsid = UUID("56fdf344-fd6d-11d0-958a-006097c9a090").bytes_le
    iid = UUID("602d4995-b13a-429b-a66e-1935e44f4317").bytes_le
    taskbar = c.c_void_p()
    ole = c.WinDLL("ole32")
    if ole.CoCreateInstance(clsid, None, 1, iid, c.byref(taskbar)) < 0:
        return False  # Fall back to Qt fullscreen if no shell is available.
    table = c.cast(taskbar, c.POINTER(c.POINTER(c.c_void_p))).contents
    try:
        initialize = c.WINFUNCTYPE(c.c_long, c.c_void_p)(table[3])  # HrInit
        if initialize(taskbar) < 0:
            return False
        mark = c.WINFUNCTYPE(c.c_long, c.c_void_p, c.c_void_p, c.c_int)(table[8])
        return mark(taskbar, hwnd, enabled) >= 0  # MarkFullscreenWindow
    finally:
        release = c.WINFUNCTYPE(c.c_ulong, c.c_void_p)(table[2])
        release(taskbar)


class Player(QDialog):
    def __init__(self, parent, project, images, audio):
        _ensure_player_fonts()
        super().__init__(parent, Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.setWindowTitle(project.title)
        self.t = t = parent.t
        self.audio = audio
        self.total = project.duration_ms + project.pad_ms
        self.stage = Stage(project, images, self)
        self.stage.setMouseTracking(True)
        self.stage.installEventFilter(self)
        self.controls = QFrame(self, objectName="controls")
        self.controls.setStyleSheet(CONTROLS)
        self.controls.setCursor(Qt.CursorShape.ArrowCursor)
        box = QVBoxLayout(self.controls)
        box.setContentsMargins(20, 10, 20, 13)
        box.setSpacing(6)
        timeline = QHBoxLayout()
        timeline.setSpacing(12)
        self.elapsed = QLabel("0:00")
        self.elapsed.setFixedWidth(46)
        timeline.addWidget(self.elapsed)
        self.scrubber = Scrubber(self.total)
        self.scrubber.setAccessibleName(t("Перемотка"))
        self.scrubber.sliderPressed.connect(self.begin_seek)
        self.scrubber.sliderReleased.connect(self.end_seek)
        self.scrubber.valueChanged.connect(self.preview_seek)
        timeline.addWidget(self.scrubber, 1)
        timeline.addWidget(QLabel(clock(self.total)))
        box.addLayout(timeline)
        row = self.control_row = QHBoxLayout()
        row.setSpacing(8)
        self.toggle = button("", self.toggle_pause, "pause", primary=True)
        self.toggle.setFixedSize(44, 44)
        row.addWidget(self.toggle)
        self.vocals = None
        self.vocal_volume = None
        # Coalesce quick changes to speed and pitch.
        self.apply_timer = QTimer(self, singleShot=True, interval=45)
        self.apply_timer.timeout.connect(self.apply_effects)
        if getattr(audio, "has_vocals", False) is True:
            row.addStretch()
            column = QVBoxLayout()
            column.setSpacing(3)
            column.addWidget(QLabel(t("Вокал"), alignment=Qt.AlignmentFlag.AlignCenter))
            self.vocals = button("", self.toggle_vocals)
            self.vocals.setObjectName("vocals")
            self.vocals.setCheckable(True)
            self.vocals.setFixedSize(60, 30)
            self.vocals.setAccessibleName(t("Вокал"))
            column.addWidget(self.vocals)
            row.addLayout(column)
            self.vocal_volume = Adjustment(
                t("Уровень вокала"), t("Громкость вокала от 0% до 100% с шагом 10%"),
                0, VOCAL_FULL, audio.vocal_level, step=VOCAL_STEP, formatter=lambda value: f"{value}%",
            )
            self.vocal_volume.changed.connect(self.adjust_vocals)
            row.addWidget(self.vocal_volume)
            self.update_vocals()
        self.speed = Adjustment(
            t("Скорость"), t("Скорость без изменения тональности"), 10, 30, 20,
            formatter=lambda value: f"{value / 20:.2f}×",
        )
        self.key = Adjustment(t("Тональность"), t("Сдвиг в полутонах"), -6, 6, 0)
        self.adjustments = (self.speed, self.key)
        for adjustment in self.adjustments:
            row.addStretch()
            row.addWidget(adjustment)
            adjustment.changed.connect(self.apply_timer.start)
        row.addStretch()
        for symbol, tip, callback in (("reset", t("Сбросить настройки звука"), self.reset),
                                      ("exit", t("Выйти") + "  ·  Esc", self.reject)):
            action = button("", callback, symbol)
            action.setFixedSize(38, 38)
            action.setToolTip(tip)
            action.setAccessibleName(tip)
            row.addWidget(action)
        box.addLayout(row)
        for btn in self.findChildren(QPushButton):
            btn.setAutoDefault(False)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide_timer = QTimer(self, singleShot=True, interval=2800)
        self.hide_timer.timeout.connect(self.hide_controls)
        self.frame_timer = QTimer(self, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self.frame_timer.timeout.connect(self.tick)

    def run(self):
        hwnd = None
        try:
            # Explicit placement prevents QDialog from centering against the
            # work area, which excludes the taskbar and can shift the dialog.
            screen = self.parentWidget().screen()
            self.setScreen(screen)
            self.setGeometry(screen.geometry())
            self.showFullScreen()
            if QGuiApplication.platformName() == "windows":
                # The shell puts the taskbar behind an active fullscreen
                # window. Raise once on launch without pinning over Alt+Tab.
                self.raise_()
                self.activateWindow()
                handle = int(self.winId())
                if _mark_fullscreen(handle, True):
                    hwnd = handle
            self.audio.play()
            self.show_controls()
            self.deadline = perf_counter()
            self.frame_timer.start(0)
            self.exec()
        finally:
            self.frame_timer.stop()
            self.hide_timer.stop()
            self.apply_timer.stop()
            self.audio.close()
            if hwnd is not None:
                _mark_fullscreen(hwnd, False)
            self.deleteLater()

    def resizeEvent(self, event):
        self.stage.setGeometry(self.rect())
        max_width = 830 if self.vocal_volume is not None else 700
        width = min(max_width, self.width() - 24)
        compact = self.height() < 520
        layout = self.controls.layout()
        side = 8 if width < 670 else 20
        self.control_row.setSpacing(4 if width < 670 else 8)
        layout.setContentsMargins(side, 3 if compact else 10, side, 5 if compact else 13)
        layout.setSpacing(1 if compact else 6)
        height = self.controls.sizeHint().height()
        bottom = 8 if compact else 19
        self.controls.setGeometry((self.width() - width) // 2, self.height() - height - bottom, width, height)

    def tick(self):
        if self.audio.error or (self.audio.finished and not self.scrubber.isSliderDown()):
            self.accept()
            return
        if not self.scrubber.isSliderDown():
            position = self.audio.position_ms
            if position != self.stage.position_ms:
                self.stage.set_position(position)
            if self.controls.isVisible():
                self.scrubber.setValue(round(position))
        # Skip missed deadlines, never count frames to infer song position.
        self.deadline += 1 / FPS
        now = perf_counter()
        if self.deadline < now:
            self.deadline = now + 1 / FPS
        self.frame_timer.start(max(1, round(1000 * (self.deadline - now))))

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseMove:
            self.show_controls()
        elif event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self.toggle_pause()
        return False

    def show_controls(self):
        if self.controls.isHidden():
            self.stage.unsetCursor()
            self.controls.show()
        paused = self.audio.paused
        tip = self.t("Играть" if paused else "Пауза") + "  ·  " + self.t("Пробел")
        if self.toggle.toolTip() != tip:
            self.toggle.setIcon(icon("play" if paused else "pause", INK))
            self.toggle.setToolTip(tip)
            self.toggle.setAccessibleName(tip)
        self.hide_timer.start()

    def hide_controls(self):
        if self.audio.paused or self.scrubber.isSliderDown():
            return
        if self.controls.rect().contains(self.controls.mapFromGlobal(QCursor.pos())):
            self.hide_timer.start()
            return
        self.controls.hide()
        self.stage.setCursor(Qt.CursorShape.BlankCursor)

    def begin_seek(self):
        self.resume = not self.audio.paused
        self.audio.pause()

    def preview_seek(self, value):
        self.elapsed.setText(clock(value))
        if self.scrubber.isSliderDown():
            self.stage.set_position(value)

    def end_seek(self):
        self.audio.seek(self.scrubber.value())
        if self.resume and not self.audio.finished:
            self.audio.play()
        self.show_controls()

    def toggle_pause(self):
        if not self.scrubber.isSliderDown():
            if self.audio.paused:
                self.audio.play()
            else:
                self.audio.pause()
            self.show_controls()

    def update_vocals(self):
        enabled = self.audio.vocals
        self.vocal_volume.set_value(self.audio.vocal_level, notify=False)
        self.vocals.setChecked(enabled)
        self.vocals.setText(self.t("Вкл" if enabled else "Выкл"))
        self.vocals.setToolTip(self.t("Выключить вокал" if enabled else "Включить вокал"))

    def adjust_vocals(self):
        self.audio.set_vocal_level(self.vocal_volume.value)
        self.update_vocals()
        self.show_controls()

    def toggle_vocals(self, enabled):
        self.audio.set_vocals(enabled)
        self.update_vocals()
        self.show_controls()

    def apply_effects(self):
        self.audio.configure(self.speed.value / 20, self.key.value)
        self.show_controls()

    def reset(self):
        self.apply_timer.stop()
        for adjustment in self.adjustments:
            adjustment.set_value(adjustment.default, notify=False)
        self.audio.reset()
        if self.vocal_volume is not None:
            self.update_vocals()
        self.show_controls()

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self.toggle_pause()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right) and not self.scrubber.isSliderDown():
            self.audio.seek(self.audio.position_ms + (5000 if key == Qt.Key.Key_Right else -5000))
            self.show_controls()
        else:
            super().keyPressEvent(event)


def play_song(parent, path: Path):
    try:
        with TemporaryDirectory(prefix="karaoke-") as directory:
            project, track, images = unpack(path, Path(directory), include_original=True)
            original = Path(directory) / ORIGINAL
            audio = AudioPlayer(track, project.duration_ms, project.pad_ms,
                                original=original if original.is_file() else None)
            player = Player(parent, project, images, audio)
            player.run()
            if audio.error:
                raise RuntimeError(audio.error)
    except (OSError, ValueError, RuntimeError) as exc:
        QMessageBox.warning(parent, parent.t("Не удалось открыть файл караоке."), parent.t(str(exc)) or path.name)
