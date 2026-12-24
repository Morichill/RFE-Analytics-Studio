import argparse
from datetime import datetime
from importlib.metadata import distributions
from hashlib import sha256
import json
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .datasets import atomic_json, file_digest
from .projects import MANIFEST, SUPPORTED_SCHEMAS, project_path
from .resource_lock import resource_lease


ROOT = Path(__file__).resolve().parents[1]
BUILD_MANIFEST = "release.json"
VERSION = "1.8.0"
WINDOWS_TARGETS = {"win-amd64": "x86_64-pc-windows-msvc", "win-arm64": "aarch64-pc-windows-msvc"}
BUILD_PATTERN = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.]+)?"


def file_inventory(root, skip=()):
    return {path.relative_to(root).as_posix(): file_digest(path)
            for path in sorted(root.rglob("*")) if path.is_file() and path.name not in skip
            and "__pycache__" not in path.parts}


def pe_platform(path):
    with Path(path).open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError(f"{path} · ожидается Windows PE")
        stream.seek(60)
        offset = stream.read(4)
        if len(offset) == 4:
            stream.seek(struct.unpack("<I", offset)[0])
            if stream.read(4) == b"PE\0\0":
                machine = stream.read(2)
                if machine == b"d\x86":
                    return "win-amd64"
                if machine == b"d\xaa":
                    return "win-arm64"
    raise ValueError(f"{path} · требуется Windows x64 или ARM64")


def verify_build(path, copy_safe=False, check_host=True):
    root = Path(path).resolve()
    data = json.loads((root / BUILD_MANIFEST).read_text(encoding="utf-8"))
    if data.get("schema") != 1 or not re.fullmatch(BUILD_PATTERN, data.get("version", "")):
        raise ValueError("Некорректная версия комплекта")
    if data.get("build_id") != build_id(data):
        raise ValueError("Манифест сборки изменён")
    target_platform = data.get("platform")
    if target_platform not in WINDOWS_TARGETS or pe_platform(root / "runtime/python.exe") != target_platform:
        raise ValueError("Архитектура встроенного Python отличается от манифеста")
    if check_host and (platform.system() != "Windows" or pe_platform(sys.executable) != target_platform):
        raise ValueError(f"Комплект предназначен для {target_platform}")
    listed = data["files"]
    if not isinstance(listed, dict):
        raise ValueError("Состав комплекта отличается от манифеста")
    if copy_safe:
        actual = {file.relative_to(root).as_posix() for file in root.rglob("*")
                  if file.is_file() and file.name != BUILD_MANIFEST and "__pycache__" not in file.parts
                  and not file.relative_to(root).parts[0] == "Data"}
        if actual != set(listed):
            raise ValueError("Состав комплекта отличается от манифеста")
    for name, digest in listed.items():
        file = project_path(root, name)
        if not file.is_file() or file_digest(file) != digest:
            raise ValueError(f"{name} · файл отсутствует или изменён")
    for name in ("runtime/python.exe", "studio/__main__.py", "Start Portable.cmd"):
        if name not in listed:
            raise ValueError(f"В комплекте нет {name}")
    return data


def build_id(data):
    fields = {key: value for key, value in data.items() if key != "build_id"}
    return sha256(json.dumps(fields, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


def build(output, runtime_archive, wheelhouse=None, build_version=VERSION, channel="preview"):
    output = Path(output).resolve()
    runtime_archive = Path(runtime_archive).resolve()
    wheelhouse = Path(wheelhouse).resolve() if wheelhouse else None
    if output.exists():
        raise ValueError("Папка нового комплекта уже существует")
    if not re.fullmatch(BUILD_PATTERN, build_version):
        raise ValueError("Укажите версию X.Y.Z")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".rfe-build-", dir=output.parent) as temp:
        target = Path(temp) / "bundle"
        target.mkdir()
        runtime = target / "runtime"
        runtime.mkdir()
        with ZipFile(runtime_archive) as source:
            for item in source.infolist():
                if "/" in item.filename or "\\" in item.filename or item.filename in {".", ".."}:
                    raise ValueError("Неожиданный путь во встроенном Python")
            source.extractall(runtime)
        site = runtime / "python312._pth"
        if not site.is_file():
            raise ValueError("Требуется встраиваемая сборка Python 3.12")
        target_platform = pe_platform(runtime / "python.exe")
        if pe_platform(runtime / "pythonw.exe") != target_platform:
            raise ValueError("Архитектура графического запуска отличается от среды Python")
        site.write_text("python312.zip\n.\n..\n../packages\nimport site\n", encoding="ascii")
        shutil.copytree(ROOT / "studio", target / "studio", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "examples", target / "examples", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("README.md", "OPERATOR.md", "OPERATOR.en.md", "ROADMAP-1000.md", "requirements.txt",
                     "inventory_usb.ps1", "ccd_bridge.ps1"):
            shutil.copy2(ROOT / name, target / name)
        shutil.copytree(ROOT / "packaging", target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        uv = shutil.which("uv")
        if not uv:
            raise OSError("Для подготовки комплекта требуется uv на компьютере сборки")
        dependencies = [uv, "pip", "install", "--only-binary", ":all:", "--target", str(target / "packages"),
                        "--python-platform", WINDOWS_TARGETS[target_platform], "--python-version", "3.12",
                        "-r", str(ROOT / "requirements.txt")]
        if wheelhouse:
            dependencies.extend(("--no-index", "--find-links", str(wheelhouse)))
        subprocess.run(dependencies, check=True)
        qt_core = target / "packages/PySide6/Qt6Core.dll"
        if pe_platform(qt_core) != target_platform:
            raise ValueError("Архитектура Qt отличается от среды Python")
        native = platform.system() == "Windows" and pe_platform(sys.executable) == target_platform
        if native:
            subprocess.run([str(runtime / "python.exe"), "-B", "-m", "studio", "validate",
                            str(target / "examples/demo-1000.json"), "--demo"],
                           cwd=target, check=True, stdout=subprocess.DEVNULL)
        data = {"schema": 1, "version": build_version, "channel": channel, "platform": target_platform,
                "project_schema": list(SUPPORTED_SCHEMAS), "runtime_sha256": file_digest(runtime_archive),
                "drivers": {"ni_visa": "system", "s100_sdk": "operator provided"},
                "packages": {row.metadata["Name"]: row.version for row in distributions(path=[str(target / "packages")])},
                "files": file_inventory(target)}
        data["build_id"] = build_id(data)
        atomic_json(target / BUILD_MANIFEST, data)
        verify_build(target, copy_safe=True, check_host=False)
        target.rename(output)
    return output


def install(source, location, project=None):
    source, location = Path(source).resolve(), Path(location).resolve()
    data = verify_build(source, copy_safe=True)
    check_project(project, data)
    versions = location / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    with resource_lease(str(location), "Подготовка версии Studio"):
        pointer = location / "active.json"
        current = read_pointer(pointer)
        target = versions / data["version"]
        if target.exists():
            raise ValueError(f"Версия уже установлена · {data['version']}")
        with TemporaryDirectory(prefix=".rfe-stage-", dir=versions) as temp:
            staged = Path(temp) / "release"
            shutil.copytree(source, staged, ignore=lambda directory, names: {"Data"}
                            if Path(directory) == source and "Data" in names else set())
            verify_build(staged, copy_safe=True)
            staged.rename(target)
        launcher = location / "Start Installed.ps1"
        temporary_launcher = location / ".Start Installed.ps1.tmp"
        shutil.copy2(target / "Start Installed.ps1", temporary_launcher)
        temporary_launcher.replace(launcher)
        atomic_json(pointer, {"version": data["version"], "previous": current.get("version"),
                              "time": datetime.now().isoformat(), "action": "install",
                              "project": str(Path(project).resolve()) if project else current.get("project")})
    return target


def read_pointer(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def check_project(project, build):
    if project:
        with (Path(project) / MANIFEST).open(encoding="utf-8") as file:
            version = json.load(file)["version"]
        if version not in build["project_schema"]:
            raise ValueError(f"Версия формата проекта {version} несовместима с этой сборкой")


def rollback(location, project=None):
    location = Path(location).resolve()
    pointer = location / "active.json"
    with resource_lease(str(location), "Возврат версии Studio"):
        current = read_pointer(pointer)
        previous = current.get("previous")
        if not previous or not re.fullmatch(BUILD_PATTERN, previous):
            raise ValueError("Отсутствует предыдущая версия")
        data = verify_build(location / "versions" / previous)
        check_project(project or current.get("project"), data)
        atomic_json(pointer, {**current, "version": previous, "previous": current["version"],
                              "time": datetime.now().isoformat(), "action": "rollback"})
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
    check = sub.add_parser("verify")
    check.add_argument("bundle", type=Path)
    check.add_argument("--cross", action="store_true")
    deploy = sub.add_parser("install")
    deploy.add_argument("bundle", type=Path)
    deploy.add_argument("location", type=Path)
    deploy.add_argument("--project", type=Path)
    back = sub.add_parser("rollback")
    back.add_argument("location", type=Path)
    back.add_argument("--project", type=Path)
    args = cli.parse_args(argv)
    try:
        if args.action == "build":
            result = build(args.output, args.runtime, args.wheelhouse, args.version, args.channel)
        elif args.action == "verify":
            data = verify_build(args.bundle, copy_safe=True, check_host=not args.cross)
            result = {key: value for key, value in data.items() if key != "files"}
        elif args.action == "install":
            result = install(args.bundle, args.location, args.project)
        else:
            result = rollback(args.location, args.project)
        print(json.dumps({"status": "ok", "result": str(result) if isinstance(result, Path) else result},
                         ensure_ascii=True))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}, ensure_ascii=True), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
