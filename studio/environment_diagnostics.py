import ctypes
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
import platform
import struct
import sys

from .spectrum import sdk_directory
from .support import timestamp
from .support_package import PACKAGES


SOURCES = {
    "Python": "https://www.python.org/downloads/",
    "Qt for Python": "https://doc.qt.io/qtforpython-6/gettingstarted.html",
    "NI-VISA": "https://www.ni.com/en/support/downloads/drivers/download.ni-visa.html",
    "PyVISA-py": "https://pyvisa.readthedocs.io/projects/pyvisa-py/en/stable/installation.html",
}
PE_MACHINES = {0x14C: "x86", 0x8664: "x86_64", 0x1C4: "arm", 0xAA64: "arm64", 0xA64E: "arm64x"}
ELF_MACHINES = {3: "x86", 62: "x86_64", 40: "arm", 183: "arm64"}
MACHINES = {"amd64": "x86_64", "x86_64": "x86_64", "i386": "x86", "i686": "x86", "x86": "x86",
            "arm64": "arm64", "aarch64": "arm64", "armv7l": "arm"}


def binary_machine(path):
    try:
        with Path(path).open("rb") as stream:
            head = stream.read(64)
            if head[:2] == b"MZ" and len(head) >= 64:
                stream.seek(int.from_bytes(head[60:64], "little"))
                pe = stream.read(6)
                if pe[:4] == b"PE\0\0":
                    return PE_MACHINES.get(int.from_bytes(pe[4:6], "little"))
            if head[:4] == b"\x7fELF" and len(head) >= 20 and head[5] in (1, 2):
                return ELF_MACHINES.get(int.from_bytes(head[18:20], "little" if head[5] == 1 else "big"))
    except OSError:
        pass
    return None


def windows_file_version(path):
    if sys.platform != "win32":
        return None
    api = ctypes.windll.version
    filename = str(path)
    size = api.GetFileVersionInfoSizeW(filename, None)
    if not 0 < size <= 1024 * 1024:
        return None
    buffer = ctypes.create_string_buffer(size)
    if not api.GetFileVersionInfoW(filename, 0, size, buffer):
        return None
    value = ctypes.c_void_p()
    length = ctypes.c_uint()
    if not api.VerQueryValueW(buffer, "\\", ctypes.byref(value), ctypes.byref(length)) or length.value < 16:
        return None
    signature, _, high, low = struct.unpack("<4I", ctypes.string_at(value, 16))
    return f"{high >> 16}.{high & 65535}.{low >> 16}.{low & 65535}" if signature == 0xFEEF04BD else None


def library_details(path, architecture):
    path = Path(path)
    if not path.is_absolute():
        return {"name": path.name, "status": "loader_path_unresolved", "architecture": None, "version": None}
    # Avoid network shares during an offline check.
    local = not str(path).startswith(("\\\\", "//"))
    available = local and path.is_file()
    machine = binary_machine(path) if available else None
    compatible = machine == architecture or machine == "arm64x" and architecture == "arm64"
    status = ("compatible_architecture" if compatible else "wrong_architecture" if machine else
              "unknown_architecture" if available else "missing" if local else "remote_path")
    return {"name": path.name, "status": status, "architecture": machine,
            "version": windows_file_version(path) if available else None}


def package_versions():
    packages = {}
    for package in PACKAGES:
        try:
            packages[package] = version(package)
        except PackageNotFoundError:
            packages[package] = None
    return packages


def visa_candidates():
    from pyvisa.ctwrapper.highlevel import IVIVisaLibrary
    return IVIVisaLibrary.get_library_paths()


def environment(visa_backend="auto"):
    machine = platform.machine().casefold()
    architecture = MACHINES.get(machine, machine)
    runtime = binary_machine(sys.executable) or architecture
    packages = package_versions()
    try:
        from PySide6.QtCore import qVersion

        qt, qt_status = qVersion(), "available"
    except (ImportError, OSError):
        qt, qt_status = None, "missing_or_unloadable"
    try:
        candidates = ([visa_backend] if visa_backend not in {"auto", "@ivi", "@py"}
                      else [] if visa_backend == "@py" else visa_candidates())
        native = [library_details(path, runtime) for path in candidates]
        native_status = ("not_requested" if visa_backend == "@py" else "detected"
                         if native else "missing")
    except (ImportError, OSError, ValueError):
        native, native_status = [], "unavailable"
    python_backend = ("missing_core" if not packages["PyVISA"] else "available"
                      if packages["PyVISA-py"] and find_spec("pyvisa_py") else "missing")
    mode = visa_backend if visa_backend in {"auto", "@ivi", "@py"} else "custom"
    sdk = library_details(sdk_directory() / "CCDUSBDCOM01.dll", "x86")
    if sys.platform != "win32":
        sdk["status"] = "windows_only"
    elif sdk["status"] == "compatible_architecture":
        sdk["status"] = "requires_x86_bridge"
    return {"schema": 2, "time": timestamp(), "network": "offline", "system": platform.system(),
            "architecture": architecture, "runtime_architecture": runtime, "python": platform.python_version(),
            "python_bits": struct.calcsize("P") * 8, "qt": {"version": qt, "status": qt_status},
            "sdk": sdk, "packages": packages, "visa": {"requested": mode, "native_status": native_status,
                       "native": native, "python_backend": python_backend}}
