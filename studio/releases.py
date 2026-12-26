import argparse
import ctypes
from datetime import datetime
from hashlib import sha256
from importlib.metadata import distributions
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .archive_compatibility import FORMATS, check_archives, data_archive_sources, validate_capabilities
from .file_io import atomic_json, file_digest
from .project_format import SUPPORTED_SCHEMAS
from .resource_lock import ResourceBusy, resource_lease


ROOT = Path(__file__).resolve().parents[1]
BUILD_MANIFEST = "release.json"
VERSION = "1.11.0"
WINDOWS_TARGETS = {"win-amd64": "x86_64-pc-windows-msvc", "win-arm64": "aarch64-pc-windows-msvc"}
WINDOWS_MACHINES = {0x8664: "win-amd64", 0xAA64: "win-arm64"}
BUILD_PATTERN = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.]+)?"
COMPONENTS = {
    "ni_visa": {"status": "external", "purpose": "Physical VISA instruments",
                "source": "https://www.ni.com/en/support/downloads/drivers/download.ni-visa.html"},
    "s100_sdk": {"status": "external", "purpose": "Physical S-100 spectrum acquisition"},
}
LAUNCHERS = ("Start Installed.cmd", "Start Installed.pyw", "Start Installed.ps1",
             "Start Portable.cmd", "Run Portable.py")
REQUIRED_FILES = ("runtime/python.exe", "runtime/pythonw.exe", "studio/__main__.py", "Start Portable.cmd")


def native_platform():
    if os.name != "nt":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    machine = ctypes.c_ushort()
    process_machine = ctypes.c_ushort()
    function = kernel.IsWow64Process2
    function.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort))
    function.restype = ctypes.c_int
    if not function(ctypes.c_void_p(-1), ctypes.byref(process_machine), ctypes.byref(machine)):
        raise ctypes.WinError(ctypes.get_last_error())
    return WINDOWS_MACHINES.get(machine.value)


def pe_platform(path):
    with Path(path).open("rb") as stream:
        if stream.read(2) == b"MZ":
            stream.seek(60)
            offset = stream.read(4)
            if len(offset) == 4:
                stream.seek(struct.unpack("<I", offset)[0])
                if stream.read(4) == b"PE\0\0":
                    raw = stream.read(2)
                    architecture = WINDOWS_MACHINES.get(int.from_bytes(raw, "little"))
                    if architecture:
                        return architecture
    raise ValueError(f"{path} · требуется Windows PE x64 или ARM64")


def link(path):
    return path.is_symlink() or path.is_junction()


def reserved_windows_name(name):
    checker = getattr(ntpath, "isreserved", None)
    return checker(name) if checker else PureWindowsPath(name).is_reserved()


def inventory(root):
    for directory, folders, names in os.walk(root):
        folder = Path(directory)
        folders[:] = sorted(name for name in folders if name != "__pycache__"
                            and not (folder == root and name.casefold() == "data"))
        for name in folders:
            if link(folder / name):
                raise ValueError(f"В комплекте обнаружена ссылка · {folder / name}")
        for name in sorted(names):
            path = folder / name
            if (folder == root and name == BUILD_MANIFEST) or path.suffix == ".pyc":
                continue
            if link(path):
                raise ValueError(f"В комплекте обнаружена ссылка · {path}")
            yield path.relative_to(root).as_posix(), path


def local_file(root, name):
    if not isinstance(name, str) or not name or "\\" in name:
        raise ValueError("Некорректный путь в манифесте")
    parts = name.split("/")
    if (parts[0].casefold() == "data" or name == BUILD_MANIFEST
            or any(not part or part in {".", ".."} or part.rstrip(" .") != part
                   or reserved_windows_name(part) or re.search(r'[<>:"|?*\x00-\x1f]', part)
                   for part in parts)):
        raise ValueError(f"Некорректный путь в манифесте · {name}")
    path = root.joinpath(*parts)
    if not path.resolve().is_relative_to(root) or any(link(item) for item in (path, *path.parents) if item != root
                                                         and item.is_relative_to(root)):
        raise ValueError(f"Файл комплекта находится вне папки · {name}")
    return path


def build_id(data):
    fields = {key: value for key, value in data.items() if key != "build_id"}
    return sha256(json.dumps(fields, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


def read_version(value):
    if not isinstance(value, str) or not re.fullmatch(BUILD_PATTERN, value):
        raise ValueError("Некорректная версия комплекта")
    return value


def version_order(value):
    number, _, suffix = read_version(value).partition("-")
    return tuple(map(int, number.split("."))), not suffix, suffix


def verify_build(path, copy_safe=False, check_host=True):
    root = Path(path).resolve()
    data = json.loads((root / BUILD_MANIFEST).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] not in (1, 2):
        raise ValueError("Неизвестный формат комплекта")
    read_version(data.get("version"))
    if "channel" in data and data["channel"] not in {"preview", "stable"}:
        raise ValueError("Неизвестный канал комплекта")
    if data.get("build_id") != build_id(data):
        raise ValueError("Манифест сборки изменён")
    target = data.get("platform")
    if target not in WINDOWS_TARGETS:
        raise ValueError("Неизвестная архитектура комплекта")
    if check_host and native_platform() != target:
        raise ValueError(f"Комплект предназначен для {target}")
    listed = data.get("files")
    schemas = data.get("project_schema")
    if (not isinstance(schemas, list) or not schemas or any(type(schema) is not int or schema < 1 for schema in schemas)
            or not isinstance(listed, dict) or len({name.casefold() for name in listed}) != len(listed)):
        raise ValueError("Состав комплекта отличается от манифеста")
    if "archive_formats" in data:
        validate_capabilities(data["archive_formats"])
    required = REQUIRED_FILES if data["schema"] == 2 else tuple(name for name in REQUIRED_FILES if name != "runtime/pythonw.exe")
    if data["schema"] == 2:
        required += (*LAUNCHERS, "packages/PySide6/Qt6Core.dll", "offline-components.json")
    for name in required:
        if name not in listed:
            raise ValueError(f"В комплекте нет {name}")
    if copy_safe and {name for name, _ in inventory(root)} != set(listed):
        raise ValueError("Состав комплекта отличается от манифеста")
    for name, digest in listed.items():
        file = local_file(root, name)
        if not file.is_file() or file_digest(file) != digest:
            raise ValueError(f"{name} · файл отсутствует или изменён")
    for executable in ("runtime/python.exe", "runtime/pythonw.exe", "packages/PySide6/Qt6Core.dll"):
        if executable in listed and pe_platform(root / executable) != target:
            raise ValueError(f"{executable} · архитектура отличается от манифеста")
    return data


def prepare_runtime(archive, directory):
    directory.mkdir()
    with ZipFile(archive) as source:
        seen = set()
        for item in source.infolist():
            name = item.filename
            if (not re.fullmatch(r"[a-zA-Z0-9_.-]+", name) or name.endswith(".")
                    or reserved_windows_name(name) or name.casefold() in seen):
                raise ValueError("Неожиданный путь во встроенном Python")
            seen.add(name.casefold())
        source.extractall(directory)
    paths = [file for file in directory.glob("python3*._pth") if file.name in {"python312._pth", "python313._pth"}]
    if len(paths) != 1 or not paths[0].with_suffix(".zip").is_file():
        raise ValueError("Требуется встраиваемая сборка Python 3.12 или 3.13")
    return paths[0]


def build(output, runtime_archive, wheelhouse=None, build_version=VERSION, channel="preview"):
    output, runtime_archive = Path(output).resolve(), Path(runtime_archive).resolve()
    read_version(build_version)
    if output.exists():
        raise ValueError("Папка нового комплекта уже существует")
    if channel not in {"preview", "stable"}:
        raise ValueError("Неизвестный канал комплекта")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".rfe-build-", dir=output.parent) as temp:
        target = Path(temp) / "bundle"
        target.mkdir()
        runtime = target / "runtime"
        site = prepare_runtime(runtime_archive, runtime)
        python_minor = "3." + site.stem.removeprefix("python3")
        target_platform = pe_platform(runtime / "python.exe")
        if pe_platform(runtime / "pythonw.exe") != target_platform:
            raise ValueError("Архитектура графического запуска отличается от среды Python")
        site.write_text(f"{site.stem}.zip\n.\n..\n../packages\nimport site\n", encoding="ascii")
        for folder in ("studio", "examples"):
            shutil.copytree(ROOT / folder, target / folder, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("README.md", "OPERATOR.md", "OPERATOR.en.md", "ROADMAP-1000.md", "requirements.txt",
                     "inventory_usb.ps1", "ccd_bridge.ps1"):
            shutil.copy2(ROOT / name, target / name)
        for name in (*LAUNCHERS, "Install Studio.cmd", "Run Studio.pyw", "OFFLINE-WINDOWS.md"):
            shutil.copy2(ROOT / "packaging" / name, target / name)
        uv = shutil.which("uv")
        if not uv:
            raise OSError("Для подготовки комплекта требуется uv на компьютере сборки")
        dependencies = [uv, "--no-config", "pip", "install", "--only-binary", ":all:", "--target",
                        str(target / "packages"), "--python-platform", WINDOWS_TARGETS[target_platform],
                        "--python-version", python_minor, "-r", str(ROOT / "requirements.txt")]
        wheel_inputs = {}
        if wheelhouse:
            wheelhouse = Path(wheelhouse).resolve()
            wheel_inputs = {wheel.name: file_digest(wheel) for wheel in sorted(wheelhouse.glob("*.whl"))}
            if not wheel_inputs:
                raise ValueError("Папка локальных зависимостей не содержит пакетов wheel")
            dependencies.extend(("--no-index", "--offline", "--find-links", str(wheelhouse)))
        subprocess.run(dependencies, check=True)
        if pe_platform(target / "packages/PySide6/Qt6Core.dll") != target_platform:
            raise ValueError("Архитектура Qt отличается от среды Python")
        if native_platform() == target_platform:
            subprocess.run([str(runtime / "python.exe"), "-B", "-m", "studio", "validate",
                            str(target / "examples/demo-1000.json"), "--demo"], cwd=target, check=True,
                           stdout=subprocess.DEVNULL)
        packages = {row.metadata["Name"]: row.version for row in distributions(path=[str(target / "packages")])}
        data = {"schema": 2, "version": build_version, "channel": channel, "platform": target_platform,
                "project_schema": list(SUPPORTED_SCHEMAS), "archive_formats": FORMATS,
                "runtime_sha256": file_digest(runtime_archive),
                "python": python_minor, "drivers": COMPONENTS, "packages": dict(sorted(packages.items())),
                "wheel_inputs": wheel_inputs}
        atomic_json(target / "offline-components.json", {**data, "offline": True})
        data["files"] = {name: file_digest(path) for name, path in inventory(target)}
        data["build_id"] = build_id(data)
        atomic_json(target / BUILD_MANIFEST, data)
        verify_build(target, copy_safe=True, check_host=False)
        target.rename(output)
    return output


def archive_build(bundle, output):
    root, output = Path(bundle).resolve(), Path(output).resolve()
    if output.is_relative_to(root) or output.exists():
        raise ValueError("Выберите новый ZIP вне папки проверяемого комплекта")
    data = verify_build(root, copy_safe=True, check_host=False)
    manifest = (root / BUILD_MANIFEST).read_bytes()
    if json.loads(manifest.decode("utf-8-sig")) != data:
        raise ValueError("Манифест изменился при упаковке")
    with TemporaryDirectory(prefix=".rfe-zip-", dir=output.parent) as temp:
        staged = Path(temp) / "bundle.zip"
        with ZipFile(staged, "w") as archive:
            for name in sorted((*data["files"], BUILD_MANIFEST)):
                entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                entry.compress_type = ZIP_DEFLATED
                if name == BUILD_MANIFEST:
                    archive.writestr(entry, manifest)
                    continue
                digest = sha256()
                with archive.open(entry, "w", force_zip64=True) as target, (root / name).open("rb") as source:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(block)
                        target.write(block)
                if digest.hexdigest() != data["files"][name]:
                    raise ValueError(f"{name} · файл изменился при упаковке")
        staged.rename(output)
    return output


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def read_pointer(path):
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    read_version(data["version"])
    if data.get("previous") is not None:
        read_version(data["previous"])
    return data


def data_location(location, current):
    if current.get("data"):
        return Path(current["data"])
    if (location / "app" / BUILD_MANIFEST).is_file() and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "RFE Analytics Studio" / "Data"
    return location / "Data"


def archive_status(location, current, project, data, archive=None):
    defaults = data_archive_sources(data_location(location, current))
    roots = (*defaults.get("roots", ()), archive) if archive else defaults.get("roots", ())
    report = check_archives(projects=(project, current.get("project"), *defaults.get("projects", ())),
                            roots=roots, formats=data.get("archive_formats", FORMATS),
                            project_versions=data["project_schema"])
    return {**report, "format_source": "release" if "archive_formats" in data else "legacy_baseline"}


def require_compatible_archive(location, current, project, data, archive):
    report = archive_status(location, current, project, data, archive)
    if not report["compatible"]:
        raise ValueError("\n".join(f"{row['path']} · {row['message']}" for row in report["issues"]))


def append_log(location, action, stage, **details):
    row = json.dumps({"time": now(), "action": action, "stage": stage, **details}, ensure_ascii=False)
    with (location / "install-log.jsonl").open("a", encoding="utf-8", newline="\n") as log:
        log.write(row + "\n")


def check_update(source, location, project=None, *, archive=None):
    location = Path(location).resolve()
    current = read_pointer(location / "active.json")
    data = verify_build(source, copy_safe=True)
    archives = archive_status(location, current, project, data, archive)
    old = current.get("version")
    change = ("new" if old is None else
              ("same" if current.get("build_id") == data["build_id"] else "conflict") if old == data["version"] else
              "update" if version_order(data["version"]) > version_order(old) else "older")
    return {"current": old, "available": data["version"], "change": change, "platform": data["platform"],
            "current_build_id": current.get("build_id"), "build_id": data["build_id"], "channel": data.get("channel"),
            "project_schema": data["project_schema"], "archive_formats": data.get("archive_formats", FORMATS),
            "packages": data.get("packages", {}),
            "drivers": data.get("drivers", {}), "archives": archives}


def copy_release(source, target, data):
    target.mkdir()
    for name in data["files"]:
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local_file(source, name), path)
    shutil.copy2(source / BUILD_MANIFEST, target / BUILD_MANIFEST)


def prepare_launcher(source, location, workspace):
    launcher = location / "launcher"
    first = not launcher.exists()
    if link(launcher) or (not first and pe_platform(launcher / "python.exe") != native_platform()):
        raise ValueError("Неподходящая среда запуска установленных версий")
    if first:
        runtime = workspace / "launcher"
        shutil.copytree(source / "runtime", runtime)
        site, = runtime.glob("python3*._pth")
        site.write_text(f"{site.stem}.zip\n.\n", encoding="ascii")
        runtime.rename(launcher)
    for name in LAUNCHERS[:3]:
        target = location / name
        if first or not target.is_file():
            temporary = workspace / name
            shutil.copy2(source / name, temporary)
            temporary.replace(target)


def install(source, location, project=None, *, archive=None):
    source, location = Path(source).resolve(), Path(location).resolve()
    if location.is_relative_to(source):
        raise ValueError("Выберите отдельную папку для установки")
    location.mkdir(parents=True, exist_ok=True)
    with resource_lease(str(location), "Подготовка версии Studio", location / ".install-locks"):
        pointer = location / "active.json"
        current = read_pointer(pointer)
        if not current and not (location / "app" / BUILD_MANIFEST).is_file():
            allowed = {"Data", "install-log.jsonl", ".install-locks", "versions", "launcher", *LAUNCHERS[:3]}
            if any(path.name not in allowed for path in location.iterdir()):
                raise ValueError("Выберите папку действующей установки или новую папку.")
        append_log(location, "install", "started", previous=current.get("version"))
        try:
            data = verify_build(source, copy_safe=True)
            version = data["version"]
            require_compatible_archive(location, current, project, data, archive)
            if current.get("version") and version_order(version) < version_order(current["version"]):
                raise ValueError("Комплект старее активной версии. Используйте возврат версии.")
            versions = location / "versions"
            versions.mkdir(exist_ok=True)
            if link(versions):
                raise ValueError("Каталог версий установки является ссылкой")
            target = versions / version
            with TemporaryDirectory(prefix=".rfe-stage-", dir=versions) as temp:
                workspace = Path(temp)
                if target.exists():
                    known = verify_build(target, copy_safe=True)
                    if known["build_id"] != data["build_id"]:
                        raise ValueError(f"Версия уже установлена с другим составом · {version}")
                else:
                    staged = workspace / "release"
                    copy_release(source, staged, data)
                    verify_build(staged, copy_safe=True)
                    append_log(location, "install", "staged", version=version)
                    staged.rename(target)
                if data["schema"] == 2:
                    prepare_launcher(target, location, workspace)
                elif not (location / "Start Installed.ps1").exists():
                    shutil.copy2(target / "Start Installed.ps1", location / "Start Installed.ps1")
                require_compatible_archive(location, current, project, data, archive)
                if current.get("version") == version and not project:
                    append_log(location, "install", "already_active", version=version)
                    return target
                previous = current.get("previous") if current.get("version") == version else current.get("version")
                atomic_json(pointer, {"version": version, "previous": previous, "build_id": data["build_id"],
                                      "time": now(), "action": "install", "platform": data["platform"],
                                      "project": str(Path(project).resolve()) if project else current.get("project"),
                                      "data": str(data_location(location, current))})
        except (OSError, ValueError, KeyError) as error:
            append_log(location, "install", "failed", error=str(error), active=current.get("version"))
            raise
        append_log(location, "install", "activated", version=version, previous=previous)
    return target


def rollback(location, project=None, *, archive=None):
    location = Path(location).resolve()
    pointer = location / "active.json"
    with resource_lease(str(location), "Возврат версии Studio", location / ".install-locks"):
        current = read_pointer(pointer)
        previous = current.get("previous")
        try:
            if not previous or previous == current["version"]:
                raise ValueError("Отсутствует предыдущая версия")
            data = verify_build(location / "versions" / previous, copy_safe=True)
            require_compatible_archive(location, current, project, data, archive)
            append_log(location, "rollback", "checked", version=previous, active=current["version"])
            atomic_json(pointer, {**current, "version": previous, "previous": current["version"],
                                  "build_id": data["build_id"], "time": now(), "action": "rollback"})
        except (OSError, ValueError, KeyError) as error:
            append_log(location, "rollback", "failed", error=str(error), active=current.get("version"))
            raise
        append_log(location, "rollback", "activated", version=previous, previous=current["version"])
    return previous


def main(argv=None):
    cli = argparse.ArgumentParser(description="Сборки Windows")
    sub = cli.add_subparsers(dest="action", required=True)
    make = sub.add_parser("build")
    make.add_argument("output", type=Path)
    make.add_argument("--runtime", required=True, type=Path)
    make.add_argument("--wheelhouse", type=Path)
    make.add_argument("--version", default=VERSION)
    make.add_argument("--channel", choices=("preview", "stable"), default="preview")
    verify = sub.add_parser("verify")
    verify.add_argument("bundle", type=Path)
    verify.add_argument("--cross", action="store_true")
    pack = sub.add_parser("archive")
    pack.add_argument("bundle", type=Path)
    pack.add_argument("output", type=Path)
    for action in ("install", "rollback", "check-update"):
        command = sub.add_parser(action)
        if action != "rollback":
            command.add_argument("bundle", type=Path)
        command.add_argument("location", type=Path)
        command.add_argument("--project", type=Path)
        command.add_argument("--archive", type=Path)
    args = cli.parse_args(argv)
    try:
        if args.action == "build":
            result = build(args.output, args.runtime, args.wheelhouse, args.version, args.channel)
        elif args.action == "verify":
            data = verify_build(args.bundle, copy_safe=True, check_host=not args.cross)
            result = {key: value for key, value in data.items() if key != "files"}
        elif args.action == "archive":
            result = archive_build(args.bundle, args.output)
        elif args.action == "install":
            result = install(args.bundle, args.location, args.project, archive=args.archive)
        elif args.action == "check-update":
            result = check_update(args.bundle, args.location, args.project, archive=args.archive)
        else:
            result = rollback(args.location, args.project, archive=args.archive)
        blocked = args.action == "check-update" and not result["archives"]["compatible"]
        print(json.dumps({"status": "incompatible" if blocked else "ok",
                          "result": str(result) if isinstance(result, Path) else result}, ensure_ascii=True))
    except (OSError, ValueError, KeyError, ResourceBusy, subprocess.CalledProcessError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}, ensure_ascii=True), file=sys.stderr)
        return 2
    return 2 if blocked else 0


if __name__ == "__main__":
    raise SystemExit(main())
