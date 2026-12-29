#!/usr/bin/env python3
"""Render the Don Coupe Studios brand mark (crown + neon burst + DON COUPE
lettering) as PNG app icons.  The design follows the neon sign logo: only the
crown, the "DON COUPE" lettering and the neon burst are kept.

Usage: make_icon.py OUT_DIR [FONT_TTF]
Requires PyQt6.  Renders with QImage, so no display is needed.
"""
from __future__ import annotations

import math
import os
import random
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
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtGui import QTransform

S = 1024  # design space

GREEN = QColor("#43e85a")
YELLOW = QColor("#ffd42a")
ORANGE = QColor("#ff7a2a")
RED = QColor("#ff5526")
WHITE = QColor("#f5f2ec")


def lighten(c: QColor, f: float = 0.65) -> QColor:
    return QColor(
        min(255, int(c.red() + (255 - c.red()) * f)),
        min(255, int(c.green() + (255 - c.green()) * f)),
        min(255, int(c.blue() + (255 - c.blue()) * f)),
    )


def draw_neon(p: QPainter, poly: QPolygonF, color: QColor, width: float = 13.0, closed: bool = True):
    """Draw one neon tube: soft glow, coloured tube, bright core."""
    p.save()
    p.setBrush(Qt.BrushStyle.NoBrush)
    # glow
    for w, a in ((width * 4.2, 26), (width * 2.4, 60)):
        g = QColor(color)
        g.setAlpha(a)
        pen = QPen(g, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPolygon(poly) if closed else p.drawPolyline(poly)
    # tube
    pen = QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.drawPolygon(poly) if closed else p.drawPolyline(poly)
    # core
    core = lighten(color, 0.72)
    pen = QPen(core, width * 0.34, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.drawPolygon(poly) if closed else p.drawPolyline(poly)
    p.restore()


def polar(cx: float, cy: float, r: float, deg: float) -> QPointF:
    a = math.radians(deg)
    return QPointF(cx + r * math.cos(a), cy - r * math.sin(a))


def draw_burst(p: QPainter):
    """Angular neon star burst behind the lettering."""
    cx, cy = 512.0, 512.0
    # (angle, colour, outer radius, half width in degrees)
    rays = [
        (188, ORANGE, 500, 13),
        (153, GREEN, 520, 15),
        (119, YELLOW, 470, 12),
        (86, GREEN, 505, 12),
        (53, GREEN, 520, 15),
        (19, RED, 500, 14),
        (329, ORANGE, 520, 15),
        (294, ORANGE, 505, 12),
        (257, YELLOW, 520, 13),
        (221, GREEN, 480, 12),
    ]
    for ang, col, r_out, half in rays:
        r_in = 210.0
        poly = QPolygonF([
            polar(cx, cy, r_in, ang - half),
            polar(cx, cy, r_out, ang),
            polar(cx, cy, r_in, ang + half),
        ])
        draw_neon(p, poly, col, 12.5, closed=True)


def draw_crown(p: QPainter, cx: float, cy: float, scale: float, tilt: float):
    p.save()
    p.translate(cx, cy)
    p.rotate(tilt)
    p.scale(scale, scale)

    body = QPolygonF([
        QPointF(-92, 34), QPointF(-92, -36), QPointF(-46, -4), QPointF(-10, -62),
        QPointF(30, -10), QPointF(76, -46), QPointF(92, 34),
    ])
    base = QPolygonF([QPointF(-80, 42), QPointF(80, 42), QPointF(84, 66), QPointF(-84, 66)])

    # glow + white tube lines
    for w, a in ((34, 22), (22, 44)):
        g = QColor(255, 255, 255, a)
        pen = QPen(g, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(body)
        p.drawPolygon(base)

    pen = QPen(QColor("#ffffff"), 12.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(QColor(8, 8, 10, 255))
    p.drawPolygon(body)
    p.drawPolygon(base)
    pen = QPen(QColor("#dff6ff"), 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPolygon(body)
    p.drawPolygon(base)

    # balls on the tips
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ff8a2e"))
    p.drawEllipse(QPointF(-92, -44), 12, 12)
    p.setBrush(QColor("#ffffff"))
    p.drawEllipse(QPointF(76, -54), 8.5, 8.5)
    p.drawEllipse(QPointF(-10, -70), 8.5, 8.5)
    # small accent dots
    p.setBrush(QColor("#ff8a2e"))
    p.drawEllipse(QPointF(-32, -58), 5.5, 5.5)
    p.setBrush(QColor("#43e85a"))
    p.drawEllipse(QPointF(26, -66), 5.0, 5.0)
    p.restore()


def text_path(font_family: str) -> QPainterPath:
    font = QFont(font_family)
    font.setPixelSize(250)
    font.setWeight(QFont.Weight.Bold)
    text = "DON COUP\u00c9"
    fm = QFontMetricsF(font)
    raw = QPainterPath()
    raw.addText(QPointF(0, 0), font, text)
    del fm
    # italic lean, then fit the line into the icon width and centre it
    lean = QTransform()
    lean.shear(-0.20, 0)
    sheared = lean.map(raw)
    br = sheared.boundingRect()
    target_w = 880.0
    target_h = 240.0
    sx = target_w / br.width()
    sy = min(sx, target_h / br.height())
    fit = QTransform()
    fit.translate(S / 2 - (br.left() + br.width() / 2) * sx, 560 - (br.top() + br.height() / 2) * sy)
    fit.scale(sx, sy)
    return fit.map(sheared)


def draw_text(p: QPainter, font_family: str):
    path = text_path(font_family)
    br = path.boundingRect()

    # drop shadow
    p.save()
    p.translate(0, 14)
    p.fillPath(path, QColor(0, 0, 0, 170))
    p.restore()

    # thick black keyline (separates the letters from the neon burst)
    for width, col in ((58, QColor("#000000")), (40, QColor("#0a0a0c"))):
        pen = QPen(col, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

    # cracked white fill
    grad = QLinearGradient(0, br.top(), 0, br.bottom())
    grad.setColorAt(0.0, QColor("#fbf9f5"))
    grad.setColorAt(0.55, QColor("#ece8e1"))
    grad.setColorAt(1.0, QColor("#d5d0c8"))
    p.fillPath(path, grad)

    # crack texture, clipped to the letters
    p.save()
    p.setClipPath(path)
    rnd = random.Random(1977)
    for _ in range(130):
        x = rnd.uniform(40, S - 40)
        y = rnd.uniform(br.top() + 8, br.bottom() - 8)
        pts = [QPointF(x, y)]
        ang = rnd.uniform(0, 2 * math.pi)
        for _n in range(rnd.randint(1, 3)):
            ang += rnd.uniform(-0.9, 0.9)
            ln = rnd.uniform(14, 46)
            pts.append(QPointF(pts[-1].x() + ln * math.cos(ang), pts[-1].y() + ln * math.sin(ang)))
        shade = rnd.randint(120, 175)
        c = QColor(shade - 10, shade - 14, shade - 20, rnd.randint(120, 200))
        pen = QPen(c, rnd.choice((1.4, 1.8, 2.4)), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        for i in range(len(pts) - 1):
            p.drawLine(pts[i], pts[i + 1])
    p.restore()

    # thin inner highlight on the top edge
    p.setPen(QPen(QColor(255, 255, 255, 90), 1.5))
    p.setBrush(Qt.BrushStyle.NoBrush)
    return br


def render(font_family: str, size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(QColor("#000000"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    k = size / S
    p.scale(k, k)

    # black backdrop with a faint warm glow in the middle
    bg = QRadialGradient(QPointF(S / 2, S / 2), S * 0.72)
    bg.setColorAt(0.0, QColor("#1b1512"))
    bg.setColorAt(0.55, QColor("#0b0908"))
    bg.setColorAt(1.0, QColor("#000000"))
    p.fillRect(QRectF(0, 0, S, S), bg)

    draw_burst(p)
    draw_text(p, font_family)
    draw_crown(p, 392, 168, 1.28, -9.0)
    p.end()
    return img


def main() -> int:
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "png")
    out_dir.mkdir(parents=True, exist_ok=True)
    font_ttf = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).parent / "Anton-Regular.ttf"

    app = QGuiApplication([])  # noqa: F841  (needed for QFontDatabase)
    family = "DejaVu Sans"
    if font_ttf.exists():
        fid = QFontDatabase.addApplicationFont(str(font_ttf))
        if fid >= 0:
            fams = QFontDatabase.applicationFontFamilies(fid)
            if fams:
                family = fams[0]
    print("icon font:", family)

    master = render(family, 1024)
    master.save(str(out_dir / "icon-1024.png"), "PNG")
    for sz in (512, 256, 192, 144, 128, 96, 72, 48):
        render(family, sz).save(str(out_dir / f"icon-{sz}.png"), "PNG")
    print("wrote icons to", out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
