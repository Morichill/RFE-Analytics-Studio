from weakref import WeakKeyDictionary

from PySide6.QtCore import Qt
from PySide6.QtGui import QPen
from PySide6 import QtWidgets as q
import pyqtgraph as pg

from .localization import tr, translate_filter


class Titles:
    def setWindowTitle(self, text):
        super().setWindowTitle(tr(text))


class HelpText:
    def setToolTip(self, text):
        super().setToolTip(tr(text))

    def setAccessibleName(self, text):
        super().setAccessibleName(tr(text))


class Text(HelpText):
    def __init__(self, *args, **kwargs):
        if args and isinstance(args[0], str):
            args = (tr(args[0]), *args[1:])
        super().__init__(*args, **kwargs)

    def setText(self, text):
        super().setText(tr(text))


class QMainWindow(Titles, q.QMainWindow):
    pass


class QDialog(Titles, q.QDialog):
    pass


class QLabel(Text, q.QLabel):
    pass


class QPushButton(Text, q.QPushButton):
    pass


class QCheckBox(Text, q.QCheckBox):
    pass


class Placeholder(HelpText):
    def setPlaceholderText(self, text):
        super().setPlaceholderText(tr(text))


class QLineEdit(Placeholder, q.QLineEdit):
    pass


class QPlainTextEdit(Placeholder, q.QPlainTextEdit):
    def appendPlainText(self, text):
        super().appendPlainText(tr(text))


class Suffix(HelpText):
    def setSuffix(self, text):
        super().setSuffix(tr(text))


class QSpinBox(Suffix, q.QSpinBox):
    pass


class QDoubleSpinBox(Suffix, q.QDoubleSpinBox):
    pass


class QComboBox(HelpText, q.QComboBox):
    _source_role = Qt.ItemDataRole.UserRole + 31

    def addItem(self, text, *args):
        # Preserve the source text separately from the Qt display role and enum data.
        index = self.count()
        if isinstance(text, str):
            super().addItem(tr(text), *args)
            self.setItemData(index, text, self._source_role)
        else:
            caption, *data = args
            super().addItem(text, tr(caption), *data)
            self.setItemData(index, caption, self._source_role)

    def addItems(self, texts):
        for item in texts:
            self.addItem(item)

    def setItemText(self, index, text):
        self.setItemData(index, text, self._source_role)
        super().setItemText(index, tr(text))

    def sourceText(self):
        source = self.currentData(self._source_role)
        return source if source is not None and not self.isEditable() else self.currentText()

    def findText(self, text, flags=Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchCaseSensitive):
        index = self.findData(text, self._source_role, flags)
        return index if index >= 0 else super().findText(text, flags)


class QFormLayout(q.QFormLayout):
    def addRow(self, *args):
        if args and isinstance(args[0], str):
            args = (tr(args[0]), *args[1:])
        super().addRow(*args)


class QTabWidget(q.QTabWidget):
    def addTab(self, widget, *args):
        return super().addTab(widget, *args[:-1], tr(args[-1]))

    def setTabText(self, index, text):
        super().setTabText(index, tr(text))


class QTableWidget(q.QTableWidget):
    def setHorizontalHeaderLabels(self, labels):
        super().setHorizontalHeaderLabels(tuple(map(tr, labels)))

    def setVerticalHeaderLabels(self, labels):
        super().setVerticalHeaderLabels(tuple(map(tr, labels)))


class MenuItems:
    def addAction(self, *args, **kwargs):
        if args and isinstance(args[0], str):
            args = (tr(args[0]), *args[1:])
        return super().addAction(*args, **kwargs)

    def addMenu(self, title):
        if not isinstance(title, str):
            return super().addMenu(title)
        menu = QMenu(title, self)
        super().addMenu(menu)
        return menu


class QMenu(Text, MenuItems, q.QMenu):
    pass


class QMenuBar(MenuItems, q.QMenuBar):
    pass


class QMessageBox(Titles, q.QMessageBox):
    def __init__(self, *args, **kwargs):
        if len(args) >= 3:
            args = (args[0], tr(args[1]), tr(args[2]), *args[3:])
        super().__init__(*args, **kwargs)

    def setText(self, text):
        super().setText(tr(text))

    def setInformativeText(self, text):
        super().setInformativeText(tr(text))

    def setDetailedText(self, text):
        super().setDetailedText(tr(text))

    def addButton(self, button, *args):
        return super().addButton(tr(button), *args)

    @staticmethod
    def information(parent, title, text, *args, **kwargs):
        return q.QMessageBox.information(parent, tr(title), tr(text), *args, **kwargs)

    @staticmethod
    def warning(parent, title, text, *args, **kwargs):
        return q.QMessageBox.warning(parent, tr(title), tr(text), *args, **kwargs)

    @staticmethod
    def critical(parent, title, text, *args, **kwargs):
        return q.QMessageBox.critical(parent, tr(title), tr(text), *args, **kwargs)

    @staticmethod
    def question(parent, title, text, *args, **kwargs):
        return q.QMessageBox.question(parent, tr(title), tr(text), *args, **kwargs)


class QInputDialog(q.QInputDialog):
    @staticmethod
    def getItem(parent, title, label, items, *args, **kwargs):
        captions = [tr(item) for item in items]
        # Even two English homonyms must continue to select distinct source values.
        captions = [f"{value} ({index + 1})" if captions.count(value) > 1 else value
                    for index, value in enumerate(captions)]
        chosen, accepted = q.QInputDialog.getItem(parent, tr(title), tr(label), captions, *args, **kwargs)
        return (items[captions.index(chosen)] if chosen in captions else chosen), accepted

    @staticmethod
    def getText(parent, title, label, *args, **kwargs):
        return q.QInputDialog.getText(parent, tr(title), tr(label), *args, **kwargs)

    @staticmethod
    def getMultiLineText(parent, title, label, *args, **kwargs):
        return q.QInputDialog.getMultiLineText(parent, tr(title), tr(label), *args, **kwargs)

    @staticmethod
    def getInt(parent, title, label, *args, **kwargs):
        return q.QInputDialog.getInt(parent, tr(title), tr(label), *args, **kwargs)

    @staticmethod
    def getDouble(parent, title, label, *args, **kwargs):
        return q.QInputDialog.getDouble(parent, tr(title), tr(label), *args, **kwargs)


class QFileDialog(q.QFileDialog):
    @staticmethod
    def getExistingDirectory(parent, title, *args, **kwargs):
        return q.QFileDialog.getExistingDirectory(parent, tr(title), *args, **kwargs)

    @staticmethod
    def getOpenFileName(parent, title, directory="", filters="", *args, **kwargs):
        return q.QFileDialog.getOpenFileName(parent, tr(title), directory, translate_filter(filters), *args, **kwargs)

    @staticmethod
    def getOpenFileNames(parent, title, directory="", filters="", *args, **kwargs):
        return q.QFileDialog.getOpenFileNames(parent, tr(title), directory, translate_filter(filters), *args, **kwargs)

    @staticmethod
    def getSaveFileName(parent, title, directory="", filters="", *args, **kwargs):
        source = filters.split(";;")
        localized = translate_filter(filters)
        path, selected = q.QFileDialog.getSaveFileName(parent, tr(title), directory, localized, *args, **kwargs)
        choices = localized.split(";;")
        return path, source[choices.index(selected)] if selected in choices else selected


class AccessiblePlotItem(pg.PlotItem):
    styles = (Qt.PenStyle.SolidLine, Qt.PenStyle.DashLine, Qt.PenStyle.DotLine,
              Qt.PenStyle.DashDotLine, Qt.PenStyle.DashDotDotLine)

    def __init__(self, **kwargs):
        self.contrast = False
        self.original_pens = WeakKeyDictionary()
        super().__init__(**kwargs)

    def addItem(self, item, *args, **kwargs):
        super().addItem(item, *args, **kwargs)
        if self.contrast and isinstance(item, pg.PlotDataItem) and item in self.listDataItems():
            self.style_series(item, self.listDataItems().index(item))

    def style_series(self, item, index):
        from .accessibility import HIGH_CONTRAST

        if item.opts["pen"] is not None:
            self.original_pens.setdefault(item, item.opts["pen"])
            color = (HIGH_CONTRAST.first_series, HIGH_CONTRAST.second_series)[index % 2]
            item.setPen(pg.mkPen(color, width=2, style=self.styles[index % len(self.styles)]))

    def set_contrast(self, enabled):
        if self.contrast == enabled:
            return
        self.contrast = enabled
        for index, item in enumerate(self.listDataItems()):
            if enabled:
                self.style_series(item, index)
            elif item in self.original_pens:
                item.setPen(self.original_pens.pop(item))
        if self.legend:
            for sample, _ in self.legend.items:
                sample.update()


class PlotWidget(pg.PlotWidget):
    def __init__(self, parent=None, background="default", **kwargs):
        super().__init__(parent, background, plotItem=AccessiblePlotItem(**kwargs))
        self.normal_background = background
        self.normal_axes = None
        self.setAccessibleName(tr("График"))

    def showEvent(self, event):
        super().showEvent(event)
        self.apply_contrast(bool(q.QApplication.instance().property("studio_high_contrast")))

    def apply_contrast(self, enabled):
        plot = self.getPlotItem()
        if plot.contrast == enabled:
            return
        from .accessibility import HIGH_CONTRAST

        axes = [self.getAxis(direction) for direction in ("left", "bottom")]
        if enabled:
            self.normal_axes = [(QPen(axis.pen()), QPen(axis.textPen())) for axis in axes]
            for axis in axes:
                axis.setPen(HIGH_CONTRAST.boundary)
                axis.setTextPen(HIGH_CONTRAST.text)
        else:
            for axis, (pen, text) in zip(axes, self.normal_axes):
                axis.setPen(pen)
                axis.setTextPen(text)
        self.setBackground(HIGH_CONTRAST.canvas if enabled else self.normal_background)
        plot.set_contrast(enabled)

    def setLabel(self, axis, text=None, *args, **kwargs):
        return self.getPlotItem().setLabel(axis, tr(text), *args, **kwargs)
