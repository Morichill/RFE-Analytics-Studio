from base64 import b64decode
from binascii import Error as Base64Error
import os
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QMarginsF, QRectF, QSizeF, Qt, QUrl
from PySide6.QtGui import QFont, QFontDatabase, QImage, QPageLayout, QPageSize, QPainter, QTextDocument
from PySide6.QtPrintSupport import QPrinter

from .localization import tr
from .reports import report_html


LOGICAL_DPI = 96
FURNITURE = 25


def report_font():
    if "Segoe UI" not in QFontDatabase.families() and os.name == "nt":
        fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        for name in ("segoeui.ttf", "segoeuib.ttf"):
            path = fonts / name
            if path.is_file():
                QFontDatabase.addApplicationFont(str(path))
    available = QFontDatabase.families()
    if not available:
        raise ValueError("Шрифты для печати протокола недоступны")
    return QFont("Segoe UI" if "Segoe UI" in available else "Sans Serif", 10)


def report_document(report, document=None, width=660, height=800):
    document = document if document is not None else QTextDocument()
    document.setDefaultFont(report_font())
    document.setDefaultStyleSheet("body { color: #172635; } h1 { font-size: 19pt; color: #173a53; margin: 0 0 9px; } "
                                  "h2 { font-size: 13pt; color: #173a53; margin: 13px 0 5px; } "
                                  "a { color: #174e72; } th { font-weight: bold; }")
    figure = None
    if report.get("figure_png"):
        try:
            data = b64decode(report["figure_png"], validate=True)
        except (ValueError, Base64Error) as error:
            raise ValueError("Повреждено изображение протокола") from error
        image = QImage.fromData(data, "PNG")
        if image.isNull():
            raise ValueError("Повреждено изображение протокола")
        scale = min(1.0, (width - 10) / image.width(), (height * 0.64) / image.height())
        figure = max(1, int(scale * image.width())), max(1, int(scale * image.height()))
        document.addResource(QTextDocument.ResourceType.ImageResource, QUrl("report:figure"), image)
    document.setHtml(report_html(report, figure))
    return document


def report_printer(report, pdf=None):
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    if pdf is not None:
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(str(pdf))
    options = report["options"]
    width = options["margin_mm"]
    orientation = QPageLayout.Orientation.Landscape if options["landscape"] else QPageLayout.Orientation.Portrait
    paper = QPageSize.PageSizeId.Letter if options.get("paper") == "Letter" else QPageSize.PageSizeId.A4
    layout = QPageLayout(QPageSize(paper), orientation, QMarginsF(width, width, width, width),
                         QPageLayout.Unit.Millimeter)
    if not printer.setPageLayout(layout):
        raise ValueError("Принтер не принимает выбранный формат страницы")
    printer.setDocName(report["machine"]["recipe"])
    return printer


def print_layout(report, printer):
    page = printer.pageLayout().paintRectPixels(printer.resolution())
    scale = printer.resolution() / LOGICAL_DPI
    header = FURNITURE if report["options"].get("header", True) else 0
    footer = FURNITURE if report["options"].get("footer", True) else 0
    width = page.width() / scale
    height = page.height() / scale - header - footer
    if width < 200 or height < 200:
        raise ValueError("Область печати слишком мала для протокола")
    document = report_document(report, width=width, height=height)
    document.setDocumentMargin(0)
    document.setPageSize(QSizeF(width, height))
    return document, scale, header, footer


def paint_report(report, printer):
    document, scale, header, footer = print_layout(report, printer)
    count = document.pageCount()
    if printer.printRange() == QPrinter.PrintRange.PageRange:
        first = max(1, printer.fromPage())
        last = min(count, printer.toPage() or count)
    else:
        first, last = 1, count
    if first > last:
        raise ValueError("Выбранный диапазон страниц пуст")
    if printer.pageOrder() == QPrinter.PageOrder.LastPageFirst:
        pages = range(last, first - 1, -1)
    else:
        pages = range(first, last + 1)
    width, height = document.pageSize().width(), document.pageSize().height()
    font = report_font()
    font.setPixelSize(12)
    painter = QPainter(printer)
    if not painter.isActive():
        raise OSError("Не удалось начать печать протокола")
    try:
        for index, page in enumerate(pages):
            if index and not printer.newPage():
                raise OSError("Не удалось создать следующую страницу протокола")
            painter.save()
            painter.scale(scale, scale)
            painter.setFont(font)
            if header:
                caption = "RFE Analytics Studio · " + report["machine"].get("run_id", report["machine"]["recipe"])
                caption = painter.fontMetrics().elidedText(caption, Qt.TextElideMode.ElideRight, int(width))
                painter.drawText(QRectF(0, 0, width, header), Qt.AlignmentFlag.AlignLeft, caption)
            if footer:
                caption = f'{tr("Редакция")} {report["version"]} · ' if report.get("version") else ""
                painter.drawText(QRectF(0, header + height, width, footer), Qt.AlignmentFlag.AlignRight,
                                 f"{caption}{page} / {count}")
            painter.translate(0, header)
            painter.setClipRect(QRectF(0, 0, width, height))
            top = (page - 1) * height
            painter.translate(0, -top)
            document.drawContents(painter, QRectF(0, top, width, height))
            painter.restore()
    finally:
        painter.end()
    return count


def write_report_pdf(report, path):
    path = Path(path)
    if path.suffix.casefold() != ".pdf":
        raise ValueError("Укажите расширение PDF")
    temporary = path.with_suffix(f".{uuid4().hex}.pdf")
    try:
        printer = report_printer(report, pdf=temporary)
        count = paint_report(report, printer)
        with temporary.open("rb") as file:
            if file.read(5) != b"%PDF-":
                raise OSError("PDF-протокол не записан")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return count
