from dataclasses import dataclass
from ipaddress import IPv4Address
from math import isfinite
from pathlib import Path
import re
from urllib.parse import urlsplit

from pyvisa.rname import ResourceName


TERMINATORS = {"LF": b"\n", "CR": b"\r", "CRLF": b"\r\n"}
COM_PORT = re.compile(r"COM[1-9]\d*", re.I)
UNIX_PORT = re.compile(r"/dev/(?:tty[A-Za-z0-9._+-]+|serial/by-(?:id|path)/[A-Za-z0-9._:+-]+)")


def is_serial_address(address):
    return bool(COM_PORT.fullmatch(address) or UNIX_PORT.fullmatch(address))


@dataclass(frozen=True)
class SerialProfile:
    baud: int
    data_bits: int = 8
    parity: str = "N"
    stop_bits: float = 1
    timeout: float = 1.5
    read_end: str = "LF"
    write_end: str = "LF"

    def __post_init__(self):
        if not 100 <= self.baud <= 4_000_000:
            raise ValueError("Скорость COM должна быть от 100 до 4 000 000 бод")
        if self.data_bits not in (5, 6, 7, 8) or self.parity not in "NEOMS" or len(self.parity) != 1:
            raise ValueError("Формат COM: 5–8 бит и чётность N, E, O, M или S")
        if self.stop_bits not in (1, 1.5, 2) or (self.stop_bits == 1.5 and self.data_bits != 5):
            raise ValueError("Допустим 1 или 2 стоп-бита. 1.5 применимо к режиму 5 бит")
        if not isfinite(self.timeout) or not 0.2 <= self.timeout <= 15:
            raise ValueError("Тайм-аут COM должен быть от 0.2 до 15 секунд")
        if self.read_end not in TERMINATORS or self.write_end not in TERMINATORS:
            raise ValueError("Терминатор SCPI должен быть LF, CR или CRLF")

    @property
    def label(self):
        return (f"{self.baud} {self.data_bits}{self.parity}{self.stop_bits:g} · {self.timeout:g} с"
                f" · RX {self.read_end} / TX {self.write_end}")


def parse_address(value):
    value = value.strip()
    port, separator, specification = value.partition("@")
    if is_serial_address(port):
        port = port.upper() if COM_PORT.fullmatch(port) else port
        if not separator:
            return port, None
        parts = [part.strip() for part in specification.split(",")]
        try:
            if len(parts) == 1:
                serial = SerialProfile(int(parts[0]))
            elif len(parts) in (5, 7):
                terminators = [part.upper() for part in parts[5:]]
                serial = SerialProfile(int(parts[0]), int(parts[1]), parts[2].upper(),
                                       float(parts[3]), float(parts[4]), *terminators)
            else:
                raise ValueError("Используйте COM5@9600 или COM5@9600,8,N,1,1.5,LF,LF")
        except ValueError as error:
            raise ValueError(f"{port} · {error}") from error
        return port, serial

    if "://" in value:
        address = urlsplit(value)
        if address.username or address.password or address.query or address.fragment:
            raise ValueError("Укажите прибор без учётных данных и дополнительных параметров URL")
        host = address.hostname or ""
        if ":" in host:
            raise ValueError("Текущий парсер VISA не принимает литерал IPv6. Укажите DNS-имя или адрес IPv4")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", host, re.I):
            raise ValueError("Укажите корректное имя или IPv4-адрес прибора")
        if re.fullmatch(r"[0-9.]+", host):
            IPv4Address(host)
        instrument = address.path.strip("/")
        if address.scheme == "tcp" and address.port and not instrument:
            value = f"TCPIP0::{host}::{address.port}::SOCKET"
        elif address.scheme in {"vxi11", "hislip"} and address.port is None:
            default = "inst0" if address.scheme == "vxi11" else "hislip0"
            if instrument and not re.fullmatch(r"[a-zA-Z0-9_-]+", instrument):
                raise ValueError("Некорректное имя сетевого интерфейса")
            value = f"TCPIP0::{host}::{instrument or default}::INSTR"
        else:
            raise ValueError("Для TCP укажите порт, для VXI-11 и HiSLIP — стандартный интерфейс")

    if not re.fullmatch(r"(TCPIP|USB|GPIB)[^\s]+", value, re.I):
        raise ValueError("Ожидается COM, URI сетевого прибора или адрес VISA")
    try:
        return str(ResourceName.from_string(value)), None
    except ValueError as error:
        raise ValueError(f"Некорректный адрес VISA · {value}") from error


def validate_visa(backend):
    if backend in ("auto", "@ivi", "@py"):
        return backend
    path = Path(backend)
    if path.suffix.casefold() != ".dll" or not path.is_absolute() or not path.is_file():
        raise ValueError("Выберите установленную DLL VISA или один из стандартных бэкендов")
    return str(path)
