import os
import json
from pathlib import Path
import re
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parent
    pointer = json.loads((root / "active.json").read_text(encoding="utf-8-sig"))
    version = pointer["version"]
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.]+)?", version):
        raise ValueError("Invalid Studio version")
    release = root / "versions" / version
    env = os.environ.copy()
    env.setdefault("STUDIO_DATA", pointer.get("data") or str(root / "Data"))
    env["STUDIO_INSTALL_ROOT"] = str(root)
    env.pop("STUDIO_PORTABLE", None)
    args = sys.argv[1:]
    console = Path(sys.executable).name.lower() != "pythonw.exe"
    is_cli = bool(args and args[0] in {"validate", "run", "export", "import-legacy", "import-metadata",
                                      "replay-journal", "diagnose-install", "check-archive-update"})
    if pointer.get("project") and not is_cli and not any(arg == "--project" or arg.startswith("--project=") for arg in args):
        args += ["--project", pointer["project"]]
    runtime = release / "runtime" / ("python.exe" if console else "pythonw.exe")
    if console:
        return subprocess.run([str(runtime), "-B", "-m", "studio", *args], env=env, check=False).returncode
    subprocess.Popen([str(runtime), "-B", "-m", "studio", *args], env=env)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as error:
        if sys.stderr is None:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, str(error), "RFE Analytics Studio", 0x10)
        else:
            print(str(error), file=sys.stderr)
        sys.exit(2)
