#!/bin/sh
set -eu

machine=$(uname -m)
case "$machine" in
    x86_64|aarch64) ;;
    *) printf '%s\n' 'RFE Analytics Studio requires 64-bit x86 or ARM on Linux.' >&2; exit 2 ;;
esac
if [ "$(uname -s)" != Linux ]; then
    printf '%s\n' 'This installer is for Linux.' >&2
    exit 2
fi

script=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
source=$(dirname -- "$script")
python=${PYTHON:-python3}
case "$python" in
    /*) ;;
    */*) python="$PWD/$python" ;;
esac
"$python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) and sys.maxsize > 2**32 else "RFE Studio requires 64-bit Python 3.12 or later")'
if [ -f "$source/linux-platform" ]; then
    expected=$(cat "$source/linux-platform")
    if [ "$machine" != "$expected" ]; then
        printf '%s\n' "This package is for $expected. Choose the installer for $machine." >&2
        exit 2
    fi
    "$python" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else "This offline package requires Python 3.12. Set PYTHON=python3.12.")'
    test -d "$source/wheelhouse"
fi
version=$(sed -n 's/^VERSION = "\([0-9][0-9.]*\)"$/\1/p' "$source/studio/releases.py")
test -n "$version"
root=${XDG_DATA_HOME:-"$HOME/.local/share"}
base="$root/rfe-analytics-studio"
mkdir -p "$base" "$root/applications"
base=$(CDPATH= cd -- "$base" && pwd)
target="$base/app-$version"
if [ -e "$target" ] || [ -L "$target" ]; then
    printf '%s\n' "RFE Analytics Studio $version is already installed in $target." >&2
    exit 2
fi
stage=$(mktemp -d "$base/.install-XXXXXX")
trap 'rm -rf -- "$stage"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
cp -R "$source/studio" "$source/examples" "$stage/"
cp "$script/Run Studio.pyw" "$source/requirements.txt" "$source/OPERATOR.md" "$source/OPERATOR.en.md" \
    "$source/ROADMAP-1000.md" "$stage/"
printf '%s\n' "$machine" > "$stage/linux-platform"
set -- --data "${STUDIO_DATA:-"$base/Data"}"
if [ -n "${RFE_PROJECT:-}" ]; then set -- "$@" --project "$RFE_PROJECT"; fi
if ! (cd "$stage" && "$python" -B -m studio.archive_compatibility "$@"); then
    printf '%s\n' 'Archive compatibility check failed. The current launcher is unchanged.' >&2
    exit 2
fi
set --
if [ -f "$source/linux-platform" ]; then set -- --no-index --find-links "$source/wheelhouse"; fi
"$python" -m venv "$stage/.venv"
"$stage/.venv/bin/python" -m pip --disable-pip-version-check install --only-binary=:all: "$@" -r "$stage/requirements.txt"
mv -T -- "$stage" "$target"

desktop=""
if [ "${RFE_DESKTOP_SHORTCUT:-1}" = 1 ]; then
    desktop=$(xdg-user-dir DESKTOP 2>/dev/null || true)
    if [ -z "$desktop" ] || [ "$desktop" = "$HOME" ]; then desktop="$HOME/Desktop"; fi
fi
"$target/.venv/bin/python" - "$target" "$root/applications" "$desktop" <<'PY'
import os
from pathlib import Path
import sys

target, applications = map(Path, sys.argv[1:3])
folders = [applications]
if sys.argv[3]:
    folders.append(Path(sys.argv[3]))

def argument(path):
    value = str(path).replace("%", "%%")
    for symbol in ('\\', '"', '\x60', '$'):
        value = value.replace(symbol, '\\' + symbol)
    return '"' + value.replace('\\', '\\\\') + '"'

icon = str(target / "studio/assets/rook.png").replace("\\", "\\\\")
entry = (
    "[Desktop Entry]\nType=Application\nName=RFE Analytics Studio\n"
    f"Exec={argument(target / '.venv/bin/python')} {argument(target / 'Run Studio.pyw')}\n"
    f"Icon={icon}\nTerminal=false\nCategories=Science;Education;\nStartupWMClass=rfe-analytics-studio\n"
)
for folder in folders:
    folder.mkdir(parents=True, exist_ok=True)
    link = folder / "rfe-analytics-studio.desktop"
    temporary = link.with_suffix(".desktop.new")
    with temporary.open("x", encoding="utf-8") as file:
        file.write(entry)
    os.chmod(temporary, 0o755)
    temporary.replace(link)
PY
printf '%s\n' "RFE Analytics Studio $version installed in $target."
