"""Shared desktop controls and icons."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QLabel, QPushButton, QSizePolicy

MINT = "#68f6cc"
INK = "#06231c"

PATHS = {
    "tv": "M3 4h18v13H3zM8 21h8M12 17v4",
    "wave": "M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4",
    "create": "M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4",
    "tune": "M3 7h3m5 0h10M3 17h10m5 0h3M6 7a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0M13 17a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0",
    "folder": "M4 5h5l2 2h9q2 0 2 2v9q0 2-2 2H4q-2 0-2-2V7q0-2 2-2zM2 10h20",
    "reset": "M3 4v6h6M3 10a9 9 0 1 1 2 8",
    "plus": "M5 12h14M12 5v14",
    "down": "M6 9l6 6 6-6",
    "film": "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2zM3 9h18M10 4l3 5M5 4l3 5M15 4l3 5",
    "play": "M6 4l13 8-13 8z",
    "download": "M12 3v12m-5-5 5 5 5-5M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4",
    "trash": "M3 6h18M9 6V3h6v3m4 0-1 14H6L5 6m5 4v6m4-6v6",
    "pause": "M8 5v14M16 5v14",
    "exit": "M9 5H4v14h5M9 12h12m-5-5 5 5-5 5",
    "minus": "M5 12h14",
    "search": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6",
    "library": "M3 4v16M8 4v16M13 4v16M17 5l4 14",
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
        if text:
            btn.setText(" " + text)
    if primary:
        btn.setObjectName("primary")
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.clicked.connect(callback)
    return btn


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
