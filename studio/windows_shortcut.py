import argparse
from contextlib import contextmanager
import ctypes
from pathlib import Path
from uuid import UUID


CLSID_SHELL_LINK = UUID("00021401-0000-0000-C000-000000000046")
IID_SHELL_LINK_W = UUID("000214F9-0000-0000-C000-000000000046")
IID_PERSIST_FILE = UUID("0000010B-0000-0000-C000-000000000046")
POINTER = ctypes.c_void_p
WSTRING = ctypes.c_wchar_p
INT = ctypes.c_int


def guid(uuid):
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.bytes_le)


def checked(result):
    if result < 0:
        raise OSError(f"Windows Shell Link returned HRESULT 0x{result & 0xFFFFFFFF:08X}")


def invoke(interface, index, types, *args, result=ctypes.c_long):
    vtable = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(POINTER))).contents
    return ctypes.WINFUNCTYPE(result, POINTER, *types)(vtable[index])(interface, *args)


@contextmanager
def shell_link():
    ole = ctypes.WinDLL("ole32")
    checked(ole.CoInitializeEx(None, 2))
    link, storage = POINTER(), POINTER()
    try:
        checked(ole.CoCreateInstance(guid(CLSID_SHELL_LINK), None, 1, guid(IID_SHELL_LINK_W), ctypes.byref(link)))
        checked(invoke(link, 0, (POINTER, POINTER), guid(IID_PERSIST_FILE), ctypes.byref(storage)))
        yield link, storage
    finally:
        for interface in (storage, link):
            if interface:
                invoke(interface, 2, (), result=ctypes.c_ulong)
        ole.CoUninitialize()


def create_shortcut(filename, location):
    location = Path(location).resolve(strict=True)
    target = location / "launcher" / "pythonw.exe"
    script = location / "Start Installed.pyw"
    icon = location / "Studio.ico"
    for path in (target, script, icon):
        if not path.is_file():
            raise FileNotFoundError(path)
    with shell_link() as (link, storage):
        checked(invoke(link, 20, (WSTRING,), str(target)))  # IShellLinkW::SetPath
        checked(invoke(link, 11, (WSTRING,), f'"{script}"'))  # SetArguments
        checked(invoke(link, 9, (WSTRING,), str(location)))  # SetWorkingDirectory
        checked(invoke(link, 17, (WSTRING, INT), str(icon), 0))  # SetIconLocation
        checked(invoke(storage, 6, (WSTRING, INT), str(Path(filename)), 1))  # IPersistFile::Save


def read_shortcut(filename):
    with shell_link() as (link, storage):
        checked(invoke(storage, 5, (WSTRING, INT), str(Path(filename)), 0))  # IPersistFile::Load
        target, args, icon = (ctypes.create_unicode_buffer(32768) for _ in range(3))
        icon_index = INT()
        checked(invoke(link, 3, (WSTRING, INT, POINTER, INT), target, len(target), None, 0))  # GetPath
        checked(invoke(link, 10, (WSTRING, INT), args, len(args)))  # GetArguments
        checked(invoke(link, 16, (WSTRING, INT, POINTER), icon, len(icon), ctypes.byref(icon_index)))  # GetIconLocation
        return Path(target.value), Path(args.value.strip('"')), Path(icon.value)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Create or verify a Windows desktop shortcut")
    parser.add_argument("action", choices=("create", "verify"))
    parser.add_argument("location", type=Path)
    parser.add_argument("shortcut", type=Path)
    options = parser.parse_args(argv)
    if options.action == "create":
        create_shortcut(options.shortcut, options.location)
    else:
        expected = [options.location / name for name in ("launcher/pythonw.exe", "Start Installed.pyw", "Studio.ico")]
        actual = read_shortcut(options.shortcut)
        if not all(path.samefile(reference) for path, reference in zip(actual, expected, strict=True)):
            raise ValueError(f"Unexpected shortcut paths: {actual}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
