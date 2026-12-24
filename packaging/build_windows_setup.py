import argparse
import json
import os
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description="Build a per-user Windows setup from a Studio bundle")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--makensis", default="makensis")
    args = parser.parse_args()
    bundle, output = args.bundle.resolve(), args.output.resolve()
    manifest = json.loads((bundle / "release.json").read_text(encoding="utf-8"))
    if output.exists() or output.is_relative_to(bundle) or (bundle / "Data").exists():
        parser.error("Choose a new output outside the verified bundle, and use a bundle without local Data")
    platform = manifest["platform"]
    arch, cpu = {"win-amd64": ("x64", 9), "win-arm64": ("arm64", 12)}[platform]
    script = Path(__file__).with_name("setup.nsi").resolve()
    prefix = "/" if os.name == "nt" else "-"
    defines = {"VER": manifest["version"], "ARCH": arch, "CPU": cpu, "BUNDLE": bundle, "OUTPUT": output}
    subprocess.run([args.makensis, f"{prefix}INPUTCHARSET", "UTF8",
                    *(f"{prefix}D{key}={value}" for key, value in defines.items()), str(script)],
                   check=True)


if __name__ == "__main__":
    main()
