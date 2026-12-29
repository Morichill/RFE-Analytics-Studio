import argparse
from importlib import import_module
import json
import os
from pathlib import Path
import platform
import sys
import sysconfig
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .releases import BUILD_MANIFEST, ROOT, VERSION, read_pointer, verify_build


def diagnose_installation(*, data=None, archive=None, root=ROOT):
    root = Path(root).resolve()
    platform_tag = sysconfig.get_platform().lower()
    runtime = ("arm64" if platform_tag.endswith(("aarch64", "arm64")) else
               "x64" if platform_tag.endswith(("amd64", "x86_64")) else platform_tag)
    host = {"aarch64": "arm64", "arm64": "arm64", "amd64": "x64",
            "x86_64": "x64"}.get(platform.machine().lower())
    windows = (root / BUILD_MANIFEST).is_file()
    linux = (root / "linux-platform").is_file() or (root / ".venv").is_dir() and (root / "Run Studio.pyw").is_file()
    install_root = os.environ.get("STUDIO_INSTALL_ROOT")
    layout = "windows-installed" if install_root else "windows-portable" if windows else "linux-installed" if linux else "source"
    checks = []

    def check(name, operation):
        try:
            detail = operation()
            status = "ok"
        except Exception as error:
            detail, status = str(error) or type(error).__name__, "error"
        checks.append({"check": name, "status": status, "detail": detail})

    def architecture():
        if host is None or runtime != host or sys.version_info < (3, 12) or sys.maxsize <= 2**32:
            raise ValueError(f"{platform.machine()} · {platform_tag} · Python {platform.python_version()}")
        return f"{runtime} · Python {platform.python_version()}"

    def program_files():
        for name in ("studio/__main__.py", "studio/assets/rook.png", "studio/i18n/en.json", "OPERATOR.md"):
            if not (root / name).is_file():
                raise ValueError(str(root / name))
        if windows or install_root:
            manifest = verify_build(root, copy_safe=True)
            if manifest["platform"] != platform_tag:
                raise ValueError(f"{manifest['platform']} != {platform_tag}")
            if install_root:
                base = Path(install_root).resolve()
                pointer = read_pointer(base / "active.json")
                if (pointer.get("build_id") != manifest["build_id"] or
                        (base / "versions" / pointer["version"]).resolve() != root):
                    raise ValueError(str(base / "active.json"))
                if not (base / "Start Installed.pyw").is_file():
                    raise ValueError(str(base / "Start Installed.pyw"))
            return {"build": manifest["build_id"], "files": len(manifest["files"])}
        if linux:
            marker = root / "linux-platform"
            if marker.exists() and marker.read_text(encoding="ascii").strip() != platform.machine():
                raise ValueError(str(marker))
            executable = root / ".venv/bin/python"
            if not executable.is_file() or not (root / "Run Studio.pyw").is_file():
                raise ValueError(str(root))
        return str(root)

    def storage(path):
        if path is None:
            return None
        path = Path(path).resolve()
        parent = next(folder for folder in (path, *path.parents) if folder.exists())
        with NamedTemporaryFile(dir=parent, prefix=".rfe-diagnose-") as stream:
            stream.write(b"RFE")
            stream.flush()
        return {"requested": str(path), "tested": str(parent)}

    def simulator():
        from .learning_examples import EXAMPLES, run_example
        from .results import result_rows

        with TemporaryDirectory(prefix="rfe-diagnose-") as temporary:
            directory = run_example(EXAMPLES["bench"], Path(temporary))
            records = sum(1 for _ in result_rows(directory, strict=True))
            if not records:
                raise ValueError("Empty simulator results")
            return {"records": records, "cycles": EXAMPLES["bench"].repeats}

    check("runtime", architecture)
    check("program_files", program_files)
    check("data_write", lambda: storage(data))
    if archive is not None:
        check("archive_write", lambda: storage(archive))
    parquet = "duckdb" if platform_tag == "win-arm64" else "pyarrow.parquet"
    for module in ("PySide6.QtWidgets", "pyqtgraph", "numpy", "serial", "pyvisa", "pyvisa_py",
                   "psutil", "zeroconf", "openpyxl", parquet, "ase.io.cif", "periodictable.cromermann",
                   "scipy.optimize", "scipy.linalg"):
        check(module, lambda name=module: import_module(name).__name__)
    check("simulator", simulator)
    return {"schema": 1, "version": VERSION, "layout": layout, "platform": platform_tag,
            "ok": all(row["status"] == "ok" for row in checks), "checks": checks}


def main(argv=None):
    parser = argparse.ArgumentParser(description="RFE Studio installation diagnostics")
    parser.add_argument("--data", type=Path, default=os.environ.get("STUDIO_DATA"))
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args(argv)
    report = diagnose_installation(data=args.data if args.data is not None else ROOT / "runs", archive=args.archive)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 2
