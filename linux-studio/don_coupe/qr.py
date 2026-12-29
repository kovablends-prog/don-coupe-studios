"""QR code rendering for the Wi-Fi pairing payload (pure Python, uses vendored segno)."""
from __future__ import annotations

from PyQt6.QtGui import QColor, QImage, QPainter


def qr_matrix(payload: str) -> list[list[int]]:
    from ._segno import make

    qr = make(payload, error="m")
    return [list(row) for row in qr.matrix]


def qr_image(payload: str, size: int = 240) -> QImage:
    """Black-on-white QR code as a QImage of about `size` pixels."""
    matrix = qr_matrix(payload)
    quiet = 2
    n = len(matrix)
    total = n + quiet * 2
    scale = max(1, size // total)
    px = total * scale
    img = QImage(px, px, QImage.Format.Format_RGB32)
    img.fill(QColor("#ffffff"))
    p = QPainter(img)
    p.setPen(QColor("#000000"))
    p.setBrush(QColor("#000000"))
    for y, row in enumerate(matrix):
        for x, cell in enumerate(row):
            if cell:
                p.fillRect((x + quiet) * scale, (y + quiet) * scale, scale, scale, QColor("#000000"))
    p.end()
    return img
