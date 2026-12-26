import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from studio.releases import native_platform


def prepare_data(root, configured=None):
    target = Path(configured or "Data")
    data = (root / target).resolve()
    if data == root or any(data.is_relative_to(root / name) for name in ("runtime", "packages", "studio", "examples")):
        raise ValueError("Choose a data directory outside the program files.")
    try:
        data.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=data, prefix=".rfe-write-"):
            pass
    except OSError as error:
        raise OSError(f"{data} · data directory is not writable. Reconnect the drive or use --data-dir.") from error
    return data


def main(argv=None):
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--data-dir")
    parsed, args = parser.parse_known_args(argv)
    try:
        bundle = json.loads((root / "release.json").read_text(encoding="utf-8"))
        if native_platform() != bundle["platform"]:
            raise ValueError(f"Portable bundle requires {bundle['platform']}.")
        data = prepare_data(root, parsed.data_dir or os.environ.get("STUDIO_DATA"))
    except (OSError, ValueError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 2
    os.environ["STUDIO_DATA"] = str(data)
    os.environ["STUDIO_PORTABLE"] = "1"
    os.environ.pop("STUDIO_INSTALL_ROOT", None)
    from studio.__main__ import main as studio_main

    return studio_main(args)


if __name__ == "__main__":
    sys.exit(main())
