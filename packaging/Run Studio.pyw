import os
from pathlib import Path
import sys

from studio.__main__ import main


if __name__ == "__main__":
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "RFE Analytics Studio"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "rfe-analytics-studio"
    os.environ.setdefault("STUDIO_DATA", str(base / "Data"))
    sys.exit(main())
