from PySide6.QtWidgets import (
    QHBoxLayout, QVBoxLayout,
)
from .localized_widgets import (
    QComboBox, QDialog, QFileDialog, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit,
)

from .transport import parse_address, validate_visa
from .widgets import button, header, label


class ConnectionDialog(QDialog):
    def __init__(self, addresses, backend, parent=None):
        super().__init__(parent)
        self.addresses, self.backend = addresses, backend
        self.setWindowTitle("Настройки связи")
        self.setMinimumSize(550, 470)
        layout = QVBoxLayout(self)
        layout.addLayout(header("Настройки связи", "Профили COM, адреса LAN и библиотека VISA"))
        backend_row = QHBoxLayout()
        backend_row.addWidget(label("VISA", "secondary"))
        self.engine = QComboBox()
        for caption, key in (("Автовыбор", "auto"), ("Нативная VISA", "@ivi"),
                             ("PyVISA-py", "@py"), ("Локальная DLL", "dll")):
            self.engine.addItem(caption, key)
        backend_row.addWidget(self.engine)
        self.library = QLineEdit(backend if backend not in ("auto", "@ivi", "@py") else "")
        self.library.setPlaceholderText("Абсолютный путь к DLL")
        backend_row.addWidget(self.library, 1)
        self.browse = button("Обзор…")
        self.browse.clicked.connect(self.select_library)
        backend_row.addWidget(self.browse)
        layout.addLayout(backend_row)
        instructions = label("Один адрес на строку. Примеры: COM5@9600,8,N,1,1.5,LF,LF · tcp://192.168.1.50:5025 · vxi11://rigol-lab. "
                             "Два последних параметра COM задают окончания ответа и команды.", "secondary")
        instructions.setWordWrap(True)
        layout.addWidget(instructions)
        self.edit = QPlainTextEdit("\n".join(addresses))
        layout.addWidget(self.edit, 2)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("Нормализованные адреса появятся здесь")
        layout.addWidget(self.preview, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = button("Отмена")
        apply = button("Применить и опросить", "primary")
        cancel.clicked.connect(self.reject)
        apply.clicked.connect(self.apply)
        buttons.addWidget(cancel)
        buttons.addWidget(apply)
        layout.addLayout(buttons)
        self.engine.currentIndexChanged.connect(self.update_engine)
        self.edit.textChanged.connect(self.update_preview)
        self.engine.setCurrentIndex(self.engine.findData(backend if backend in ("auto", "@ivi", "@py") else "dll"))
        self.update_engine()
        self.update_preview()

    def select_library(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать установленную библиотеку VISA", "", "DLL (*.dll)")
        if path:
            self.library.setText(path)

    def update_engine(self):
        custom = self.engine.currentData() == "dll"
        self.library.setEnabled(custom)
        self.browse.setEnabled(custom)

    def address_lines(self):
        return list(dict.fromkeys(line.strip() for line in self.edit.toPlainText().splitlines() if line.strip()))

    def update_preview(self):
        rows = []
        for line in self.address_lines():
            try:
                address, profile = parse_address(line)
                rows.append(f"{address} · {profile.label}" if profile else address)
            except ValueError as error:
                rows.append(f"{line} · {error}")
        self.preview.setPlainText("\n".join(rows))

    def apply(self):
        try:
            engine = self.engine.currentData()
            backend = validate_visa(self.library.text().strip() if engine == "dll" else engine)
            addresses = self.address_lines()
            normalized = [parse_address(line)[0] for line in addresses]
            if len(set(normalized)) != len(normalized):
                raise ValueError("Оставьте один профиль на физический адрес")
        except ValueError as error:
            QMessageBox.warning(self, "Настройки связи", str(error))
            return
        self.addresses, self.backend = addresses, backend
        self.accept()
