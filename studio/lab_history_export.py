from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pyqtgraph as pg
from PySide6.QtCore import QMarginsF, QPointF, QRectF, Qt
from PySide6.QtGui import QPageLayout, QPageSize, QPainter, QPainterPath, QPdfWriter, QPolygonF

from .lab_history import CHECK_LABELS, sample_pass_counts
from .localization import tr
from .report_printing import report_font


OUTSIDE_COLOR = "#ff6e7c"
SAMPLE_HEADERS = ("Образец", "В допуске", "Вне допуска", "Без оценки", "Доля прошедших")


def export_path(path, suffix, all_rows):
    if path.suffix.casefold() != suffix:
        path = path.with_suffix(suffix)
    if any(path.resolve().is_relative_to(row.run.directory.resolve()) for row in all_rows):
        raise ValueError("Выберите папку вне исходного прогона")
    return path


def export_samples_xlsx(path, base_rows, filtered_rows, filters, all_rows, *, series_jobs=()):
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font

    path = export_path(path, ".xlsx", all_rows)
    temporary = path.with_suffix(f".{uuid4().hex}.xlsx")
    workbook = Workbook()

    def append(sheet, values):
        sheet.append([ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value for value in values])
        for cell, value in zip(sheet[sheet.max_row], values, strict=True):
            if isinstance(value, str):
                cell.data_type = "s"

    try:
        samples = workbook.active
        samples.title = tr("По образцам")
        append(samples, tuple(map(tr, SAMPLE_HEADERS)))
        for row in sample_pass_counts(base_rows):
            append(samples, (row.sample or tr("Без образца"), row.passed, row.failed, row.unscored, row.pass_rate))
            samples.cell(samples.max_row, 5).number_format = "0.0%"
        runs = workbook.create_sheet(tr("Прогоны"))
        append(runs, tuple(map(tr, ("Начало прогона", "Прогон", "Образец", "Шаблон анализа", "Статус",
                                    "RMSE", "Макс. |Δ|", "Допуск RMSE", "Допуск макс. |Δ|"))))
        for row in filtered_rows:
            append(runs, (row.started.isoformat(timespec="milliseconds"), row.run.directory.name, row.run.sample,
                          row.template_caption, tr(CHECK_LABELS[row.status]), row.rmse, row.max_abs,
                          row.rmse_limit, row.max_abs_limit))
        info = workbook.create_sheet(tr("Фильтры сводки"))
        for label, value in filters:
            append(info, (label, value))
        append(info, (tr("Доля прошедших"), tr("В допуске / проверки с вердиктом")))
        append(info, (tr("Только вне допуска"), tr("Фильтр применяется к листу прогонов")))
        if series_jobs:
            jobs = workbook.create_sheet(tr("Задания серии"))
            append(jobs, tuple(map(tr, ("Позиция", "Прогон", "Образец", "Статус", "Описание", "Архив результатов"))))
            for job in series_jobs:
                append(jobs, (job.position, job.title, job.sample, job.state, job.reason,
                              Path(job.result).name if job.result else ""))
            jobs.freeze_panes = "B2"
            jobs.auto_filter.ref = jobs.dimensions
        for sheet in (samples, runs):
            sheet.freeze_panes = "B2"
            sheet.auto_filter.ref = sheet.dimensions
            for cell in sheet[1]:
                cell.font = Font(bold=True)
                sheet.column_dimensions[cell.column_letter].width = 23 if cell.column != 1 else 32
        info.column_dimensions["A"].width = 32
        info.column_dimensions["B"].width = 48
        workbook.save(temporary)
        temporary.replace(path)
    finally:
        workbook.close()
        temporary.unlink(missing_ok=True)


def limit_curve(plot, caption, color):
    return plot.plot(name=tr(caption), pen=pg.mkPen(color, width=1.5, style=Qt.PenStyle.DashLine),
                     connect="finite", stepMode="right", symbol="o", symbolSize=4,
                     symbolPen=color, symbolBrush=None)


def draw_metric(curve, limits_curve, rows, field, limit_field, color):
    x = [row.started.timestamp() for row in rows]
    values = [getattr(row, field) for row in rows]
    limits = [getattr(row, limit_field) for row in rows]
    exceeded = [value is not None and limit is not None and value > limit
                for value, limit in zip(values, limits, strict=True)]
    size = 6 if len(rows) <= 150 else 4
    curve.setData(x, [value if value is not None else float("nan") for value in values],
                  data=[row.run.directory for row in rows], symbol=["t" if over else "o" for over in exceeded],
                  symbolBrush=[OUTSIDE_COLOR if over else color for over in exceeded],
                  symbolSize=[size + 3 if over else size for over in exceeded])
    if all(value is None for value in limits):
        limits_curve.clear()
    elif len(x) == 1:
        limits_curve.setData([x[0] - 1, x[0] + 1], [limits[0], limits[0]], symbol=None)
    else:
        limits_curve.setData(x, [value if value is not None else float("nan") for value in limits], symbol="o")


def trend_groups(rows):
    groups = {}
    for row in rows:
        if row.digest:
            groups.setdefault(row.digest, []).append(row)
    return [group for group in groups.values() if any(row.rmse is not None for row in group)]


def paint_trend(painter, rect, rows, title, field, limit_field, color):
    graph = rect.adjusted(78, 28, -35, -38)
    x = [row.started.timestamp() for row in rows]
    values = [getattr(row, field) for row in rows]
    limits = [getattr(row, limit_field) for row in rows]
    low, high = x[0], x[-1]
    if low == high:
        low, high = low - 60, high + 60
    scale = max((value for value in (*values, *limits) if value is not None), default=0) or 1

    def point(stamp, value):
        return QPointF(graph.left() + (stamp - low) / (high - low) * graph.width(),
                       graph.bottom() - value / scale * graph.height())

    font = report_font()
    font.setPointSize(9)
    painter.setFont(font)
    painter.setPen(pg.mkColor("#172635"))
    painter.drawText(QPointF(graph.left(), rect.top() + 16), tr(title))
    for index in range(5):
        fraction = index / 4
        stamp = low + (high - low) * fraction
        y = graph.bottom() - graph.height() * fraction
        tick = point(stamp, 0).x()
        painter.setPen(pg.mkPen("#dae1e8"))
        painter.drawLine(QPointF(graph.left(), y), QPointF(graph.right(), y))
        painter.drawLine(QPointF(tick, graph.top()), QPointF(tick, graph.bottom()))
        painter.setPen(pg.mkColor("#172635"))
        painter.drawText(QPointF(rect.left() + 4, y + 4), f"{scale * fraction:.5g}")
        date = datetime.fromtimestamp(stamp).strftime("%d.%m %H:%M")
        painter.drawText(QPointF(tick - painter.fontMetrics().horizontalAdvance(date) / 2, graph.bottom() + 18), date)

    for readings, dashed in ((limits, True), (values, False)):
        line = QPainterPath()
        previous = None
        if dashed and len(x) == 1 and limits[0] is not None:
            line.moveTo(point(low, limits[0]))
            line.lineTo(point(high, limits[0]))
        for stamp, value in zip(x, readings, strict=True):
            if value is None:
                previous = None
                continue
            current = point(stamp, value)
            if previous is None:
                line.moveTo(current)
            else:
                if dashed:
                    line.lineTo(current.x(), previous.y())
                line.lineTo(current)
            previous = current
        painter.strokePath(line, pg.mkPen(color, width=1.6, style=Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine))
    for stamp, value, limit in zip(x, values, limits, strict=True):
        if value is None:
            continue
        center = point(stamp, value)
        if limit is not None and value > limit:
            painter.setBrush(pg.mkColor("#b82638"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(QPolygonF([center + QPointF(-4, -4), center + QPointF(4, -4), center + QPointF(0, 4)]))
        else:
            painter.setBrush(pg.mkColor(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(center, 2.5, 2.5)


def export_history_pdf(path, rows, filters, all_rows, *, allow_empty=False):
    groups = trend_groups(rows)
    if not groups:
        if not allow_empty:
            raise ValueError("В выбранных проверках нет данных для графика")
        groups = [()]
    path = export_path(path, ".pdf", all_rows)
    temporary = path.with_suffix(f".{uuid4().hex}.pdf")
    try:
        writer = QPdfWriter(str(temporary))
        writer.setResolution(96)
        writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Landscape,
                                         QMarginsF(12, 12, 12, 12)))
        title = tr("Сводка проверок по шаблонам")
        writer.setTitle(title)
        painter = QPainter(writer)
        if not painter.isActive():
            raise OSError("Не удалось открыть устройство векторной записи")
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            width, height = painter.viewport().width(), painter.viewport().height()
            for index, group in enumerate(groups, 1):
                if index > 1 and not writer.newPage():
                    raise OSError("Не удалось добавить страницу PDF")
                painter.setPen(pg.mkColor("#172635"))
                for y, size, label in (
                    (20, 15, title), (43, 11, group[-1].template_caption if group else
                                      tr("В выбранных проверках нет данных для графика")),
                    (63, 9, "  ·  ".join(f"{key} — {value}" for key, value in filters[:2])),
                    (80, 9, "  ·  ".join(f"{key} — {value}" for key, value in filters[2:])),
                    (97, 9, tr("Пунктир — допуск. Красный треугольник — превышение.") if group else ""),
                    (height - 5, 9, f"{index} / {len(groups)}"),
                ):
                    font = report_font()
                    font.setPointSize(size)
                    painter.setFont(font)
                    painter.drawText(0, y, painter.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, width))
                if not group:
                    continue
                chart_height = (height - 127) / 2
                paint_trend(painter, QRectF(0, 107, width, chart_height), group, "RMSE", "rmse", "rmse_limit", "#15706b")
                paint_trend(painter, QRectF(0, 111 + chart_height, width, chart_height), group,
                            "Макс. |Δ|", "max_abs", "max_abs_limit", "#925608")
        finally:
            painter.end()
        if not temporary.is_file() or not temporary.stat().st_size:
            raise OSError("Векторный файл не был записан")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
