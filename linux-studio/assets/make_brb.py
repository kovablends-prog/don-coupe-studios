#!/usr/bin/env python3
"""Render the bundled Picture-scene screens: brb.png ("BE RIGHT BACK") and
starting-soon.png ("STARTING SOON") at 1280x720.

Usage: make_brb.py OUT_DIR [FONT_TTF]
"""
from __future__ import annotations

import math
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QPainter,
    QPen,
    QPolygonF,
    QRadialGradient,
)

W, H = 1280, 720
GREEN, YELLOW, ORANGE, RED = QColor("#43e85a"), QColor("#ffd42a"), QColor("#ff7a2a"), QColor("#ff5526")


def polar(cx, cy, r, deg):
    a = math.radians(deg)
    return QPointF(cx + r * math.cos(a), cy - r * math.sin(a))


def neon(p: QPainter, poly: QPolygonF, color: QColor, width: float = 5.0):
    for w, a in ((width * 4.0, 28), (width * 2.2, 62)):
        c = QColor(color)
        c.setAlpha(a)
        p.setPen(QPen(c, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(poly)
    p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPolygon(poly)


def render(family: str, title: str, subtitle: str) -> QImage:
    img = QImage(W, H, QImage.Format.Format_ARGB32)
    img.fill(QColor("#000000"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    bg = QRadialGradient(QPointF(W / 2, H / 2), W * 0.62)
    bg.setColorAt(0.0, QColor("#1b1512"))
    bg.setColorAt(0.6, QColor("#0a0808"))
    bg.setColorAt(1.0, QColor("#000000"))
    p.fillRect(QRectF(0, 0, W, H), bg)

    # neon burst behind everything
    cx, cy = W / 2, H / 2
    for ang, col, r_out, half in ((170, ORANGE, 560, 8), (140, GREEN, 590, 9), (105, YELLOW, 560, 8),
                                  (72, GREEN, 590, 9), (36, RED, 560, 8), (325, ORANGE, 590, 9),
                                  (288, YELLOW, 570, 8), (215, GREEN, 580, 8)):
        poly = QPolygonF([polar(cx, cy, 210, ang - half), polar(cx, cy, r_out, ang), polar(cx, cy, 210, ang + half)])
        neon(p, poly, col, 4.0)

    # title
    font = QFont(family)
    font.setPixelSize(180)
    fm = QFontMetricsF(font)
    px = 150
    while fm.horizontalAdvance(title) > W * 0.82 and px > 40:
        px -= 6
        font.setPixelSize(px)
        fm = QFontMetricsF(font)
    p.setFont(font)
    text_w = fm.horizontalAdvance(title)
    x = (W - text_w) / 2
    y = H / 2 + fm.capHeight() / 2 - 6
    p.setPen(QPen(QColor(0, 0, 0, 220), 26, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawText(QPointF(x, y), title)
    p.setPen(QColor("#f6f4ef"))
    p.drawText(QPointF(x, y), title)

    # subtitle: DON COUPÉ STUDIOS with a neon underline
    sub = QFont(family)
    sub.setPixelSize(40)
    p.setFont(sub)
    sfm = QFontMetricsF(sub)
    sw = sfm.horizontalAdvance(subtitle)
    p.setPen(QColor("#e0a43a"))
    p.drawText(QPointF((W - sw) / 2, H - 70), subtitle)
    line = QPolygonF([QPointF(W / 2 - sw / 2, H - 52), QPointF(W / 2 + sw / 2, H - 52)])
    neon(p, line, GREEN, 3.0)
    p.end()
    return img


def main() -> int:
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent)
    out_dir.mkdir(parents=True, exist_ok=True)
    font_ttf = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).parent / "Anton-Regular.ttf"
    app = QGuiApplication([])  # noqa: F841  (keep alive for QFontDatabase)
    family = "DejaVu Sans"
    if font_ttf.exists():
        fid = QFontDatabase.addApplicationFont(str(font_ttf))
        if fid >= 0 and QFontDatabase.applicationFontFamilies(fid):
            family = QFontDatabase.applicationFontFamilies(fid)[0]
    render(family, "BE RIGHT BACK", "DON COUP\u00c9 STUDIOS").save(str(out_dir / "brb.png"), "PNG")
    render(family, "STARTING SOON", "DON COUP\u00c9 STUDIOS").save(str(out_dir / "starting-soon.png"), "PNG")
    print("wrote brb.png and starting-soon.png to", out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
