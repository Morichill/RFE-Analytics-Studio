from math import isfinite
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QRect, QRectF, QSize, QSizeF
from PySide6.QtGui import QColor, QFont, QPageSize, QPainter, QPainterPath, QPdfWriter, QPen
from PySide6.QtSvg import QSvgGenerator


def export_vector(path, x, y, labels, title, *, width=1000, height=610, font="Sans Serif",
                  background="#ffffff", annotations=(), subtitle=""):
    path = Path(path)
    if path.suffix.casefold() not in {".svg", ".pdf"}:
        raise ValueError("Укажите расширение SVG или PDF")
    temporary = path.with_suffix(f".{uuid4().hex}{path.suffix}")
    try:
        paint_vector(temporary, x, y, labels, title, width, height, font, background, annotations, subtitle)
        if not temporary.is_file() or not temporary.stat().st_size:
            raise OSError("Векторный файл не был записан")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def paint_vector(path, x, y, labels, title, width, height, font, background, annotations, subtitle):
    if not 240 <= width <= 4000 or not 180 <= height <= 3000:
        raise ValueError("Ширина графика 240–4000, высота 180–3000")
    bg = QColor(background)
    if not bg.isValid():
        raise ValueError("Некорректный цвет фона")
    points = [(a, b) for a, b in zip(x, y, strict=True) if isfinite(a) and isfinite(b)]
    if not points:
        raise ValueError("График не содержит числовых точек")
    page = QRectF(0, 0, width, height)
    if path.suffix.casefold() == ".svg":
        device = QSvgGenerator()
        device.setFileName(str(path))
        device.setSize(QSize(width, height))
        device.setViewBox(QRect(0, 0, width, height))
        device.setDescription(subtitle)
    else:
        device = QPdfWriter(str(path))
        device.setResolution(96)
        device.setPageSize(QPageSize(QSizeF(width * 25.4 / 96, height * 25.4 / 96), QPageSize.Unit.Millimeter))
    device.setTitle(title)
    painter = QPainter(device)
    if not painter.isActive():
        raise OSError("Не удалось открыть устройство векторной записи")
    try:
        if path.suffix.casefold() == ".pdf":
            painter.scale(painter.viewport().width() / width, painter.viewport().height() / height)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(page, bg)
        dark = bg.lightness() < 125
        ink = QColor("#edf2f7" if dark else "#142231")
        style = QFont(font, 11)

        def glyph(text, x0, y0, strong=False):
            selected = QFont(style)
            selected.setBold(strong)
            outline = QPainterPath()
            outline.addText(float(x0), float(y0), selected, text)
            painter.fillPath(outline, ink)

        gx, gy, gw, gh = 90, 82, width - 125, height - 150
        xmin, xmax = min(a for a, _ in points), max(a for a, _ in points)
        ymin, ymax = min(b for _, b in points), max(b for _, b in points)
        if xmin == xmax:
            xmin, xmax = xmin - 0.5, xmax + 0.5
        if ymin == ymax:
            ymin, ymax = ymin - 0.5, ymax + 0.5

        def plotx(a):
            return gx + (a - xmin) * gw / (xmax - xmin)

        def ploty(b):
            return gy + (ymax - b) * gh / (ymax - ymin)

        painter.setPen(QPen(QColor("#344457" if dark else "#d7e1eb"), 1))
        for index in range(6):
            fraction = index / 5
            px, py = gx + gw * fraction, gy + gh * fraction
            painter.drawLine(int(px), gy, int(px), gy + gh)
            painter.drawLine(gx, int(py), gx + gw, int(py))
            glyph(f"{xmin + (xmax - xmin) * fraction:.5g}", px - 14, gy + gh + 21)
            glyph(f"{ymax - (ymax - ymin) * fraction:.5g}", 10, py + 4)
        glyph(title[:100], gx, 28, True)
        if subtitle:
            glyph(subtitle[:100], gx, 47)
        glyph(labels[0], gx, height - 13)
        glyph(labels[1], gx, 69)
        for item in annotations:
            a, b = max(item["begin"], xmin), min(item["end"], xmax)
            if a < b:
                color = QColor(item["color"])
                color.setAlpha(70)
                painter.fillRect(QRectF(plotx(a), gy, plotx(b) - plotx(a), gh), color)
                glyph(item["text"][:60], plotx(a) + 3, gy + 17)
        curve = QPainterPath()
        shown = False
        for a, b in zip(x, y, strict=True):
            if not (isfinite(a) and isfinite(b)):
                shown = False
                continue
            (curve.lineTo if shown else curve.moveTo)(plotx(a), ploty(b))
            shown = True
        painter.setPen(QPen(QColor("#5be0c4" if dark else "#116d70"), 1.65))
        painter.drawPath(curve)
    finally:
        painter.end()
