"""Session-only conversion queue. Each recording owns its text and output."""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QProgressBar, QVBoxLayout, QWidget

from .widgets import MINT, button


@dataclass
class Track:
    path: Path
    lyrics: str | Path | None
    result: Path | None = None
    error: str = ""


class QueuePanel(QWidget):
    def __init__(self, parent):
        super().__init__()
        self.t = parent.t
        self.tracks: list[Track] = []
        self.active = None
        self.active_tracks: dict[int, tuple[int, str]] = {}
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 2)
        box.setSpacing(8)
        row = QHBoxLayout()
        self.title = QLabel(objectName="heading")
        row.addWidget(self.title, 1)
        self.add = button("", lambda: parent.pick_song(append=True), "plus")
        self.remove = button("", parent.remove_song, "minus")
        self.clear = button("", lambda: parent.set_tracks([]))
        self.actions = (self.add, self.remove, self.clear)
        for btn in self.actions:
            row.addWidget(btn)
        box.addLayout(row)
        self.overall = QProgressBar(objectName="total", textVisible=False)
        self.overall.hide()
        box.addWidget(self.overall)
        self.items = QListWidget(objectName="queue")
        self.items.setMinimumHeight(90)
        self.items.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.items.currentRowChanged.connect(parent.select_row)
        box.addWidget(self.items, 1)

    @property
    def current(self):
        index = self.items.currentRow()
        return self.tracks[index] if index >= 0 else None

    def replace(self, tracks, index=0):
        self.tracks = tracks
        with QSignalBlocker(self.items):
            self.items.clear()
            for _ in tracks:
                self.items.addItem(QListWidgetItem())
            self.items.setCurrentRow(index)
        self.translate()

    def select(self, index):
        with QSignalBlocker(self.items):
            self.items.setCurrentRow(index)
            self.items.scrollToItem(self.items.currentItem())

    def translate(self):
        t = self.t
        self.add.setText(" " + t("Добавить"))
        self.remove.setText(" " + t("Убрать"))
        self.clear.setText(t("Очистить"))
        for btn in self.actions:
            btn.setVisible(self.active is None)
        self.overall.setVisible(self.active is not None)
        self.update_title()
        for i, track in enumerate(self.tracks):
            self.update_item(i, track)

    def update_title(self):
        t = self.t
        total = len(self.tracks)
        done = sum(bool(track.result) for track in self.tracks)
        failed = sum(bool(track.error) for track in self.tracks)
        title = t("Очередь · {}").format(total)
        if done or failed or self.active is not None:
            title = t("Готово {} из {}").format(done, total)
            if self.active is not None:
                title += f"  ·  {max(0, self.overall.value())}%"
            if failed:
                title += "  ·  " + t("Ошибок {}").format(failed)
        self.title.setText(title)

    def overall_percent(self) -> int:
        if not self.tracks:
            return 0
        total = 0
        for i, track in enumerate(self.tracks):
            if track.result or track.error:
                total += 100
            elif i in self.active_tracks:
                total += self.active_tracks[i][0]
        return total // len(self.tracks)

    def update_item(self, i, track):
        t = self.t
        if track.result:
            status, colour = t("Готово"), MINT
        elif track.error:
            status, colour = t("Ошибка"), "#ffac98"
        elif i in self.active_tracks:
            pct, msg = self.active_tracks[i]
            status = f"{t(msg)} · {pct}%" if msg else t("Обработка")
            colour = "#ffca62"
        elif i == self.active:
            status, colour = t("Обработка"), "#ffca62"
        else:
            status, colour = t("В очереди"), "#e7ecfa"
        item = self.items.item(i)
        item.setText(f"{i + 1:02}    {track.path.name}    ·    {status}")
        item.setForeground(QColor(colour))
        item.setToolTip(t(track.error) if track.error else str(track.result or track.path))
