import argparse
import os
from pathlib import Path
import subprocess
import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.releases import verify_build


def main():
    parser = argparse.ArgumentParser(description="Build a per-user Windows setup from a verified Studio bundle")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--makensis", default="makensis")
    args = parser.parse_args()
    bundle, output = args.bundle.resolve(), args.output.resolve()
    if output.exists() or output.is_relative_to(bundle) or (bundle / "Data").exists():
        parser.error("Choose a new output outside the verified bundle, and use a bundle without local Data")
    manifest = verify_build(bundle, copy_safe=True, check_host=False)
    if manifest["schema"] != 2:
        parser.error("Build a version 2 offline kit before compiling Setup")
    arch, cpu = {"win-amd64": ("x64", 0x8664), "win-arm64": ("arm64", 0xAA64)}[manifest["platform"]]
    script = Path(__file__).with_name("setup.nsi").resolve()
    prefix = "/" if os.name == "nt" else "-"
    defines = {"VER": manifest["version"], "NUMVER": manifest["version"].partition("-")[0], "ARCH": arch,
               "CPU": cpu, "BUNDLE": bundle, "OUTPUT": output}
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([args.makensis, f"{prefix}INPUTCHARSET", "UTF8",
                    *(f"{prefix}D{key}={value}" for key, value in defines.items()), str(script)], check=True)


if __name__ == "__main__":
    main()
