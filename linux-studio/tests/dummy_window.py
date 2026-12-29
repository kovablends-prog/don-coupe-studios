#!/usr/bin/env python3
"""Test helper: a plain X11 window with a moving colour bar (for window capture tests)."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PyQt6.QtCore import Qt, QTimer  # noqa: E402
from PyQt6.QtGui import QColor, QPainter  # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402


class Demo(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DCS Test Window")
        self.resize(640, 360)
        self.move(120, 90)
        self.t = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._step)
        self.timer.start(33)

    def _step(self):
        self.t = (self.t + 6) % 640
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#101820"))
        colors = ["#43e85a", "#ffd42a", "#ff7a2a", "#ff5526", "#3aa0ff", "#c04cff"]
        for i, c in enumerate(colors):
            p.fillRect(0, i * self.height() // len(colors), self.width(), self.height() // len(colors), QColor(c))
        p.fillRect(self.t, 0, 60, self.height(), QColor("#ffffff"))


app = QApplication(sys.argv)
w = Demo()
w.show()
sys.exit(app.exec())
