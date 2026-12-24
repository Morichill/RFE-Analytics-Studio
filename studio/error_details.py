from dataclasses import dataclass
import re

from serial import SerialException, SerialTimeoutException

from .resource_lock import ResourceBusy


@dataclass(frozen=True)
class ErrorDetails:
    code: str
    title: str
    detail: str
    action: str
    operation: str
    resource: str = ""


REMEDIES = {
    "timeout": ("Истекло время ожидания",
                "Проверьте питание, кабель и режим удалённого управления прибора."),
    "busy": ("Ресурс занят", "Завершите опрос в другой программе или дождитесь окончания текущей операции."),
    "access": ("Нет доступа к ресурсу", "Проверьте права доступа и закройте программы, занявшие ресурс."),
    "missing": ("Файл или ресурс отсутствует", "Проверьте путь или адрес ресурса."),
    "disconnected": ("Связь с прибором потеряна", "Проверьте подключение и повторите опрос в разделе «Подключения»."),
    "invalid": ("Неверные параметры", "Сверьте введённые параметры с техническим сообщением."),
    "generic": ("Операция завершилась с ошибкой", "Сверьте настройки и техническое сообщение с журналом."),
}

WIN32 = {2: "missing", 3: "missing", 5: "access", 21: "disconnected", 31: "disconnected",
         32: "busy", 33: "busy", 121: "timeout", 1167: "disconnected", 1460: "timeout"}
VISA = {"VI_ERROR_TMO": "timeout", "VI_ERROR_RSRC_LOCKED": "busy", "VI_ERROR_RSRC_BUSY": "busy",
        "VI_ERROR_RSRC_NFOUND": "disconnected", "VI_ERROR_CONN_LOST": "disconnected",
        "VI_ERROR_INV_RSRC_NAME": "invalid", "VI_ERROR_ACCESS_DENIED": "access"}


def identify(error):
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        message = str(current)
        win32 = re.search(r"\[WinError (\d+)\]", message)
        if not win32 and isinstance(current, SerialException):
            # pySerial on Windows embeds repr(ctypes.WinError()) in its exception.
            win32 = re.search(r"\b\w+Error\(-?\d+, .*?, None, (\d+)\)\)*$", message, re.DOTALL)
        number = getattr(current, "winerror", None)
        if number is not None or win32:
            number = int(number if number is not None else win32[1])
            return f"WIN32_{number}", WIN32.get(number, "generic")
        visa = getattr(current, "abbreviation", None) or re.search(r"\bVI_ERROR_[A-Z_]+\b", message)
        if visa:
            code = visa if isinstance(visa, str) else visa[0]
            return code, VISA.get(code, "generic")
        if isinstance(current, ResourceBusy):
            return "ResourceBusy", "busy"
        if isinstance(current, (TimeoutError, SerialTimeoutException)):
            return type(current).__name__, "timeout"
        if isinstance(current, ConnectionError):
            return type(current).__name__, "disconnected"
        if isinstance(current, PermissionError):
            return "PermissionError", "access"
        if isinstance(current, FileNotFoundError):
            return "FileNotFoundError", "disconnected" if re.search(r"\bCOM\d+\b", message) else "missing"
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return type(error).__name__, "invalid" if isinstance(error, ValueError) else "generic"


def describe_error(error, operation, resource="", detail=None):
    code, kind = identify(error)
    if issue := getattr(error, "simulation_event", None):
        source = issue["source"]
        if source == "fault":
            return ErrorDetails(code, "Искусственный отказ", str(error) if detail is None else detail,
                                "Проверьте условия имитации отказа перед повтором.", operation, resource)
        if source == "replay":
            return ErrorDetails(code, "Повтор записанного обмена", str(error) if detail is None else detail,
                                "Сверьте операцию и её параметры с текущим кадром записи.", operation, resource)
    if resource.startswith(("COM", "USB", "TCPIP", "ASRL")) and code in {"WIN32_2", "WIN32_3"}:
        kind = "disconnected"
    title, action = REMEDIES[kind]
    return ErrorDetails(code, title, str(error) if detail is None else detail, action, operation, resource)
